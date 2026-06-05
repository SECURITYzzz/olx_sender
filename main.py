

import asyncio
import json
import os
import threading
import tkinter as tk
from json import JSONDecodeError
from tkinter import filedialog, messagebox, ttk

from loguru import logger

from config import (
    DEFAULT_MESSAGES_PER_ACCOUNT,
    SETTINGS_RELATIVE_PATH,
    UI_ACCENT_COLOR,
    UI_BG_COLOR,
    UI_ENTRY_WIDTH,
    UI_FONT_FAMILY,
    UI_FONT_SIZE_NORMAL,
    UI_FONT_SIZE_TITLE,
    UI_PADDING_LARGE,
    UI_PADDING_MEDIUM,
    UI_PADDING_SMALL,
    UI_TEXT_COLOR,
    UI_TEXT_HEIGHT,
    UI_TEXT_WIDTH,
    UI_WINDOW_TITLE,
)
from olx_sender import OlxSender
from utils import ensure_path_exists, get_abspath

DEFAULT_SETTINGS: dict = {
    "message": "",
    "ads": [],
    "ads_filename": "Select file",
    "proxies": [],
    "proxies_filename": "Select file",
    "accounts": {},
    "cookies_dirname": "Select folder",
    "messages_per_account": str(DEFAULT_MESSAGES_PER_ACCOUNT),
}


def load_settings() -> dict:
    path = get_abspath(SETTINGS_RELATIVE_PATH)
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return {**DEFAULT_SETTINGS, **data}
    except FileNotFoundError as exc:
        logger.warning(f"Settings file not found: {exc}")
    except JSONDecodeError:
        pass
    return DEFAULT_SETTINGS.copy()


def save_settings(settings: dict) -> None:
    path = get_abspath(SETTINGS_RELATIVE_PATH)
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(settings, f, ensure_ascii=False, indent=2)
    except OSError as exc:
        logger.error(f"Failed to save settings: {exc}")


def parse_cookies_folder(dirpath: str) -> dict[str, dict]:
    """Parse each *.txt cookie file in folder into {account_name: {cookies, client_id}}."""
    accounts: dict[str, dict] = {}
    duplicates: dict[str, int] = {}

    for filename in os.listdir(dirpath):
        if not filename.endswith(".txt"):
            continue

        account = os.path.splitext(os.path.basename(filename))[0]
        if account in duplicates:
            duplicates[account] += 1
            account_key = f"{account}({duplicates[account]})"
        else:
            duplicates[account] = 0
            account_key = account

        path = os.path.join(dirpath, filename)
        try:
            with open(path, "r", encoding="utf-8") as f:
                raw = f.read().strip()
        except OSError as exc:
            logger.error(f"Failed to read cookie file: {exc} | {filename}")
            continue

        try:
            cookies = {pair.split("=")[0]: pair.split("=", 1)[1] for pair in raw.split("; ") if "=" in pair}
        except (IndexError, ValueError) as exc:
            logger.error(f"Invalid cookie format: {exc} | {filename}")
            continue

        client_id = next(
            (
                key.split(".")[1]
                for key in cookies
                if key.startswith("auth0.") and key.endswith(".is.authenticated")
            ),
            None,
        )
        if not client_id:
            logger.error(f"auth0 client id not found in cookies | {filename}")
            continue

        accounts[account_key] = {"cookies": cookies, "client_id": client_id}

    return accounts


class App(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title(UI_WINDOW_TITLE)
        self.resizable(False, False)
        self.configure(bg=UI_BG_COLOR)

        self._setup_styles()

        settings = load_settings()
        self._ads: list[str] = settings["ads"]
        self._proxies: list[str] = settings["proxies"]
        self._accounts: dict[str, dict] = settings["accounts"]

        self._ads_filename = tk.StringVar(value=settings["ads_filename"])
        self._proxies_filename = tk.StringVar(value=settings["proxies_filename"])
        self._cookies_dirname = tk.StringVar(value=settings["cookies_dirname"])
        self._messages_per_account = tk.StringVar(value=settings["messages_per_account"])

        self._sender: OlxSender | None = None

        self._build_ui(settings)

    def _setup_styles(self) -> None:
        style = ttk.Style()
        style.theme_use("clam")

        style.configure(
            "Title.TLabel",
            font=(UI_FONT_FAMILY, UI_FONT_SIZE_TITLE, "bold"),
            background=UI_BG_COLOR,
            foreground=UI_TEXT_COLOR,
        )
        style.configure(
            "Action.TButton",
            font=(UI_FONT_FAMILY, UI_FONT_SIZE_NORMAL),
            padding=(20, 8),
        )
        style.configure(
            "Secondary.TButton",
            font=(UI_FONT_FAMILY, UI_FONT_SIZE_NORMAL),
            padding=(15, 6),
        )
        style.configure(
            "Modern.TEntry",
            fieldbackground="white",
            borderwidth=1,
            relief="solid",
        )

    def _build_ui(self, settings: dict) -> None:
        main_frame = ttk.Frame(self, padding=str(UI_PADDING_LARGE))
        main_frame.grid(row=0, column=0)

        message_frame = ttk.LabelFrame(
            main_frame,
            text="Message",
            padding=str(UI_PADDING_MEDIUM),
        )
        message_frame.grid(
            row=0, column=0, columnspan=4,
            sticky=tk.EW, pady=(0, UI_PADDING_MEDIUM),
        )

        self._message_entry = tk.Text(
            message_frame,
            height=UI_TEXT_HEIGHT,
            width=UI_TEXT_WIDTH * 2,
            font=(UI_FONT_FAMILY, UI_FONT_SIZE_NORMAL),
            relief="flat",
            borderwidth=1,
            bg="white",
            fg=UI_TEXT_COLOR,
            selectbackground=UI_ACCENT_COLOR,
            selectforeground="white",
        )
        self._message_entry.insert(tk.INSERT, settings["message"])
        self._message_entry.pack(fill=tk.BOTH, expand=True)

        sources_frame = ttk.LabelFrame(
            main_frame,
            text="Sources",
            padding=str(UI_PADDING_MEDIUM),
        )
        sources_frame.grid(
            row=1, column=0, columnspan=4,
            sticky=tk.EW, pady=(0, UI_PADDING_MEDIUM),
        )

        self._build_file_row(sources_frame, 0, "Listings:", self._ads_filename, self._select_ads_file)
        self._build_file_row(sources_frame, 1, "Proxies:", self._proxies_filename, self._select_proxies_file)
        self._build_file_row(sources_frame, 2, "Cookies folder:", self._cookies_dirname, self._select_cookies_dir)

        settings_frame = ttk.LabelFrame(
            main_frame,
            text="Settings",
            padding=str(UI_PADDING_MEDIUM),
        )
        settings_frame.grid(
            row=2, column=0, columnspan=4,
            sticky=tk.EW, pady=(0, UI_PADDING_MEDIUM),
        )

        ttk.Label(
            settings_frame,
            text="Messages per account:",
            style="Title.TLabel",
        ).grid(row=0, column=0, sticky=tk.W, padx=(0, UI_PADDING_SMALL), pady=5)

        ttk.Entry(
            settings_frame,
            textvariable=self._messages_per_account,
            width=UI_ENTRY_WIDTH,
            style="Modern.TEntry",
        ).grid(row=0, column=1, sticky=tk.W, pady=5)

        button_frame = ttk.Frame(main_frame)
        button_frame.grid(row=3, column=0, columnspan=4, pady=(UI_PADDING_SMALL, 0))

        ttk.Button(
            button_frame,
            text="Save",
            command=self._on_save,
            style="Action.TButton",
        ).pack(side=tk.LEFT, padx=(0, UI_PADDING_SMALL))

        self._start_button = ttk.Button(
            button_frame,
            text="Start",
            command=self._on_start,
            style="Action.TButton",
        )
        self._start_button.pack(side=tk.LEFT, padx=(0, UI_PADDING_SMALL))

        self._stop_button = ttk.Button(
            button_frame,
            text="Stop",
            command=self._on_stop,
            style="Action.TButton",
            state=tk.DISABLED,
        )
        self._stop_button.pack(side=tk.LEFT)

    def _build_file_row(
            self,
            parent: ttk.LabelFrame,
            row: int,
            label: str,
            variable: tk.StringVar,
            command,
    ) -> None:
        ttk.Label(parent, text=label, style="Title.TLabel").grid(
            row=row, column=0, sticky=tk.W, padx=(0, UI_PADDING_SMALL), pady=5
        )
        ttk.Button(
            parent,
            textvariable=variable,
            command=command,
            style="Secondary.TButton",
        ).grid(row=row, column=1, sticky=tk.W, pady=5)

    def _on_start(self) -> None:
        message = self._message_entry.get("1.0", tk.END).strip()
        messages_per_account_raw = self._messages_per_account.get()

        if not message:
            self._show_error("Message cannot be empty.")
            return
        if not self._ads:
            self._show_error("No listings loaded. Select a listings file.")
            return
        if not self._proxies:
            self._show_error("No proxies loaded. Select a proxies file.")
            return
        if not self._accounts:
            self._show_error("No accounts loaded. Select a cookies folder.")
            return

        try:
            messages_per_account = int(messages_per_account_raw)
        except ValueError:
            self._show_error("Messages per account must be an integer.")
            return

        self._sender = OlxSender(proxies=self._proxies, accounts=self._accounts)
        self._start_button.configure(state=tk.DISABLED)
        self._stop_button.configure(state=tk.NORMAL)

        def worker() -> None:
            try:
                asyncio.run(self._sender.run(
                    message=message,
                    ads=self._ads,
                    messages_per_account=messages_per_account,
                ))
            except Exception as exc:
                logger.exception(f"Worker crashed: {exc}")
            finally:
                self.after(0, self._on_worker_done)

        threading.Thread(target=worker, daemon=True).start()

    def _on_stop(self) -> None:
        if self._sender:
            self._sender.request_stop()
            self._stop_button.configure(state=tk.DISABLED)

    def _on_worker_done(self) -> None:
        self._sender = None
        self._start_button.configure(state=tk.NORMAL)
        self._stop_button.configure(state=tk.DISABLED)

    def _select_ads_file(self) -> None:
        filepath = filedialog.askopenfilename(
            title="Select listings file",
            filetypes=(("Text files", "*.txt"), ("All files", "*.*")),
        )
        if not filepath:
            return
        with open(filepath, "r", encoding="utf-8") as f:
            self._ads = f.read().split()
        self._ads_filename.set(os.path.basename(filepath))

    def _select_proxies_file(self) -> None:
        filepath = filedialog.askopenfilename(
            title="Select proxies file",
            filetypes=(("Text files", "*.txt"), ("All files", "*.*")),
        )
        if not filepath:
            return
        with open(filepath, "r", encoding="utf-8") as f:
            self._proxies = f.read().split()
        self._proxies_filename.set(os.path.basename(filepath))

    def _select_cookies_dir(self) -> None:
        dirpath = filedialog.askdirectory(title="Select cookies folder")
        if not dirpath:
            return
        self._accounts = parse_cookies_folder(dirpath)
        self._cookies_dirname.set(
            f"{os.path.basename(dirpath)} ({len(self._accounts)} accounts)"
        )

    def _on_save(self) -> None:
        save_settings({
            "message": self._message_entry.get("1.0", tk.END).strip(),
            "ads": self._ads,
            "ads_filename": self._ads_filename.get(),
            "proxies": self._proxies,
            "proxies_filename": self._proxies_filename.get(),
            "accounts": self._accounts,
            "cookies_dirname": self._cookies_dirname.get(),
            "messages_per_account": self._messages_per_account.get(),
        })
        messagebox.showinfo("Success", "Settings saved!")

    @staticmethod
    def _show_error(message: str) -> None:
        messagebox.showerror("Error", message)
        logger.error(message)


def main() -> None:
    ensure_path_exists(SETTINGS_RELATIVE_PATH)
    app = App()
    app.mainloop()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        logger.exception(exc)
