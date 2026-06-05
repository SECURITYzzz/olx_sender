import asyncio
import base64
import hashlib
import json
import os
import re
import ssl
import uuid
from asyncio import Event, Lock, Queue, Semaphore
from json import JSONDecodeError
from typing import Literal

import certifi
from aiohttp import ClientError, ClientSession, TCPConnector
from bs4 import BeautifulSoup
from loguru import logger

from config import (
    MAX_REQUEST_RETRIES,
    OLX_APOLLO_TOKEN_URL,
    OLX_AUTH_URL,
    OLX_CALLBACK_URL,
    OLX_CONVERSATIONS_URL,
    OLX_TOKEN_URL,
    RATE_LIMIT_DELAY_SECONDS,
    RATE_LIMIT_MAX_DELAY_SECONDS,
    REQUEST_TIMEOUT_SECONDS,
    RETRY_BASE_DELAY_SECONDS,
)


class OlxSender:
    def __init__(self, proxies: list[str], accounts: dict[str, dict]) -> None:
        self._proxies_source = proxies
        self._accounts = accounts  # {account_name: {"cookies": {...}, "client_id": str}}
        self._stop_event = Event()
        self._proxy_lock = Lock()
        self._send_lock = Lock()
        self._messages_sent = 0

        # initialized in run() inside the worker's event loop
        self._proxies: Queue[str] | None = None
        self._ads: Queue[str] | None = None

        self._rate_limit_delay = RATE_LIMIT_DELAY_SECONDS

    def request_stop(self) -> None:
        self._stop_event.set()

    @property
    def is_stopped(self) -> bool:
        return self._stop_event.is_set()

    async def run(
            self,
            message: str,
            ads: list[str],
            messages_per_account: int,
    ) -> None:
        logger.info("Starting OLX sender...")

        # queues must be created in the same event loop that consumes them
        self._proxies = Queue()
        self._ads = Queue()
        for proxy in self._proxies_source:
            await self._proxies.put(proxy)
        for ad in ads:
            await self._ads.put(ad)

        try:
            await asyncio.gather(*[
                self._run_account(
                    account=account,
                    message=message,
                    messages_per_account=messages_per_account,
                )
                for account in self._accounts
            ])
        except Exception as exc:
            logger.error(f"Sender run failed: {exc}")
        finally:
            logger.info(f"Done. Messages sent: {self._messages_sent}")

    async def _run_account(
            self,
            account: str,
            message: str,
            messages_per_account: int,
    ) -> None:
        ssl_context = ssl.create_default_context(cafile=certifi.where())
        cookies = self._accounts[account]["cookies"]
        client = ClientSession(
            connector=TCPConnector(ssl=ssl_context),
            cookies=cookies,
        )
        self._accounts[account]["client"] = client
        self._accounts[account]["semaphore"] = Semaphore(1)

        try:
            proxy = await self._next_proxy()
            if not proxy:
                logger.warning(f"No proxies available | account={account}")
                return
            self._accounts[account]["proxy"] = proxy

            await self._refresh_access_token(account)
            if not self._accounts[account].get("access_token"):
                logger.error(f"Authorization failed | account={account}")
                return

            await self._refresh_apollo_token(account)
            if not self._accounts[account].get("apollo_token"):
                logger.error(f"Could not obtain apollo token | account={account}")
                return

            tasks = []
            for _ in range(messages_per_account):
                if self.is_stopped:
                    break
                try:
                    ad_url = self._ads.get_nowait()
                except asyncio.QueueEmpty:
                    break
                tasks.append(self._process_ad(ad_url=ad_url, account=account, message=message))

            await asyncio.gather(*tasks)
            logger.info(f"Account finished | account={account}")
        except Exception as exc:
            logger.error(f"Account run failed: {exc} | account={account}")
        finally:
            await client.close()

    async def _process_ad(self, ad_url: str, account: str, message: str) -> None:
        if self.is_stopped:
            return

        logger.info(f"Parsing listing | {ad_url}")
        ad_data = await self._parse_ad(ad_url=ad_url, account=account)
        if not ad_data:
            return

        try:
            body = message.strip().format_map({
                "name": ad_data["name"],
                "title": ad_data["title"],
            })
        except KeyError as exc:
            logger.error(f"Unknown placeholder {exc} in message template | {ad_url}")
            return

        semaphore = self._accounts[account]["semaphore"]
        async with semaphore:
            await self._send_message(
                account=account,
                ad_id=ad_data["ad_id"],
                ad_url=ad_url,
                body=body,
            )

    async def _parse_ad(self, ad_url: str, account: str) -> dict | None:
        html = await self._fetch(
            method="GET",
            url=ad_url,
            account=account,
            response_format="text",
        )
        if not html:
            logger.warning(f"Empty response for listing | {ad_url}")
            return None

        soup = BeautifulSoup(html, "lxml")
        aside = soup.find("div", attrs={"data-testid": "aside"})

        title_tag = aside.find("h4", class_="css-1kc83jo") if aside else None
        name_tag = aside.find("h4", class_="css-1lcz6o7") if aside else None
        title = title_tag.text.strip() if title_tag else ""
        name = name_tag.text.strip() if name_tag else ""

        match = re.search(
            r'window\.__PRERENDERED_STATE__=\s*"(.*?)";\s*window\.__TAURUS__',
            html,
            re.DOTALL,
        )
        if not match:
            logger.warning(f"Prerendered state not found | {ad_url}")
            return None

        try:
            state = json.loads(match.group(1).replace(r"\"", '"'))
        except JSONDecodeError as exc:
            logger.warning(f"Failed to parse prerendered state: {exc} | {ad_url}")
            return None

        ad_info = state.get("ad", {}).get("ad") or {}
        ad_id = ad_info.get("id")
        if not ad_id:
            logger.warning(f"ad_id not found in state | {ad_url}")
            return None

        return {"name": name, "title": title, "ad_id": ad_id}

    async def _send_message(
            self,
            account: str,
            ad_id: int,
            ad_url: str,
            body: str,
    ) -> None:
        access_token = self._accounts[account].get("access_token")
        if not access_token:
            logger.warning(f"No access token, skipping send | account={account} {ad_url}")
            return

        payload = json.dumps({
            "message": {
                "attachments": [],
                "text": body,
                "message_id": str(uuid.uuid4()),
            },
            "ad_id": ad_id,
        })
        headers = {
            "authorization": f"Bearer {access_token}",
            "content-type": "application/json",
        }

        resp = await self._fetch(
            method="POST",
            url=OLX_CONVERSATIONS_URL,
            account=account,
            headers=headers,
            data=payload,
        )
        if not resp:
            logger.warning(f"Send failed | account={account} {ad_url}")
            return

        async with self._send_lock:
            self._messages_sent += 1
            logger.info(
                f"Sent | account={account} total={self._messages_sent} {ad_url}"
            )

    async def _refresh_access_token(self, account: str) -> None:
        cc = _encode_json({
            "cc": 1,
            "groups": "C0001:1,C0002:1,C0003:1,C0004:1,gad:1",
        })
        code_verifier = _random_urlsafe(32)
        code_challenge = base64.urlsafe_b64encode(
            hashlib.sha256(code_verifier.encode()).digest()
        ).rstrip(b"=").decode()
        st = _encode_json({"sl": _random_urlsafe(16), "ss": _random_urlsafe(16)})
        state = base64.urlsafe_b64encode(str(uuid.uuid4()).encode()).rstrip(b"=").decode()
        client_id = self._accounts[account]["client_id"]

        auth_params = {
            "cc": cc,
            "client_id": client_id,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
            "prompt": "none",
            "redirect_uri": OLX_CALLBACK_URL,
            "response_mode": "web_message",
            "response_type": "code",
            "scope": "openid profile email offline_access",
            "st": st,
            "state": state,
        }

        html = await self._fetch(
            method="GET",
            url=OLX_AUTH_URL,
            account=account,
            params=auth_params,
            response_format="text",
        )
        if not html:
            return

        match = re.search(r"var authorizationResponse = (\{.*?\});", html, re.DOTALL)
        if not match:
            logger.error(f"Authorization response not found | account={account}")
            return

        try:
            auth_response = json.loads(match.group(1))
        except JSONDecodeError as exc:
            logger.error(f"Failed to parse authorization response: {exc} | account={account}")
            return

        response = auth_response.get("response", {})
        if "error" in response:
            logger.error(
                f"Authorization error: {response.get('error_description')} | account={account}"
            )
            return

        code = response.get("code")
        if not code:
            logger.error(f"No authorization code returned | account={account}")
            return

        token_data = {
            "client_id": client_id,
            "redirect_uri": OLX_CALLBACK_URL,
            "st": st,
            "cc": cc,
            "code_verifier": code_verifier,
            "code": code,
            "grant_type": "authorization_code",
        }
        token_resp = await self._fetch(
            method="POST",
            url=OLX_TOKEN_URL,
            account=account,
            data=token_data,
        )
        if not token_resp:
            return

        self._accounts[account]["access_token"] = token_resp.get("access_token")

    async def _refresh_apollo_token(self, account: str) -> None:
        access_token = self._accounts[account].get("access_token")
        if not access_token:
            await self._refresh_access_token(account)
            access_token = self._accounts[account].get("access_token")
        if not access_token:
            return

        resp = await self._fetch(
            method="POST",
            url=OLX_APOLLO_TOKEN_URL,
            account=account,
            headers={"authorization": f"Bearer {access_token}"},
        )
        data = resp.get("data") if resp else None
        token = data.get("token") if data else None
        self._accounts[account]["apollo_token"] = token

    async def _fetch(
            self,
            method: str,
            url: str,
            account: str,
            max_retries: int = MAX_REQUEST_RETRIES,
            response_format: Literal["json", "text"] = "json",
            timeout: int = REQUEST_TIMEOUT_SECONDS,
            **kwargs,
    ) -> dict | str | None:
        client: ClientSession = self._accounts[account]["client"]

        for attempt in range(max_retries):
            if self.is_stopped:
                return None

            proxy = self._accounts[account].get("proxy")
            if not proxy:
                logger.warning(f"No proxy for account | account={account}")
                return None

            try:
                async with client.request(
                        method,
                        url,
                        proxy=f"http://{proxy}",
                        timeout=timeout,
                        **kwargs,
                ) as response:
                    body = await self._parse_response(response, response_format)

                    if response.status in (200, 201):
                        return body

                    if response.status == 429:
                        logger.warning(
                            f"Rate limited, sleeping {self._rate_limit_delay}s | "
                            f"{method} {url} attempt={attempt + 1}/{max_retries}"
                        )
                        await asyncio.sleep(self._rate_limit_delay)
                        self._rate_limit_delay = min(
                            self._rate_limit_delay + 1, RATE_LIMIT_MAX_DELAY_SECONDS
                        )
                        continue

                    if response.status == 401:
                        logger.info(f"401 received, refreshing tokens | {method} {url}")
                        if url == OLX_APOLLO_TOKEN_URL or url.startswith(
                                "https://ireland.apollo.olxcdn.com"
                        ):
                            await self._refresh_apollo_token(account)
                        else:
                            await self._refresh_access_token(account)
                        continue

                    logger.error(
                        f"HTTP {response.status} (attempt {attempt + 1}/{max_retries}) "
                        f"| {method} {url} | {str(body)[:200]}"
                    )

            except (asyncio.TimeoutError, ClientError) as exc:
                logger.warning(
                    f"Request failed (attempt {attempt + 1}/{max_retries}): "
                    f"{type(exc).__name__}: {exc} | {method} {url} proxy={proxy}"
                )
                new_proxy = await self._next_proxy()
                if not new_proxy:
                    logger.warning("Proxy pool exhausted.")
                    return None
                self._accounts[account]["proxy"] = new_proxy
                await asyncio.sleep(RETRY_BASE_DELAY_SECONDS ** attempt)

        logger.error(f"All {max_retries} attempts exhausted | {method} {url}")
        return None

    async def _next_proxy(self) -> str | None:
        async with self._proxy_lock:
            if self._proxies is None or self._proxies.empty():
                return None
            return await self._proxies.get()

    @staticmethod
    async def _parse_response(response, response_format: Literal["json", "text"]):
        content_type = response.headers.get("Content-Type", "")
        if response_format == "json" and "application/json" in content_type:
            return await response.json()
        if response_format == "text" or "text/html" in content_type:
            return await response.text()
        try:
            return await response.json(content_type=None)
        except Exception:
            return await response.text()


def _random_urlsafe(num_bytes: int) -> str:
    return base64.urlsafe_b64encode(os.urandom(num_bytes)).rstrip(b"=").decode()


def _encode_json(data: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()
