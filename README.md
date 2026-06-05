# OLX Sender

> [Русская версия](README.ru.md)

Automated messaging tool for the [OLX Portugal](https://www.olx.pt) marketplace. Performs the OAuth2 PKCE login flow per account cookie, parses listings, and sends a custom message to each seller through the official chat API.

## Features

- Multi-account dispatch — each account runs concurrently with its own session
- OAuth2 PKCE login flow using browser cookies (`auth0.*.is.authenticated`)
- Concurrent listing processing via `asyncio.gather`
- Proxy rotation with automatic swap on connection failure
- Automatic token refresh on 401, exponential back-off on 429
- Tkinter GUI with persistent settings between runs
- Stop button to interrupt the run at any time

## Project Structure

```
├── main.py           # entry point, GUI
├── olx_sender.py     # OAuth flow, parsing and messaging logic
├── config.py         # constants, URLs, UI theme
├── utils.py          # path helpers
└── settings/
    └── settings.json # created automatically
```

## Installation

```bash
pip install -r requirements.txt
```

## Usage

```bash
python main.py
```

## Configuration

| Field | Description |
|---|---|
| Message | Text to send (supports placeholders, see below) |
| Listings | Text file with one listing URL per line |
| Proxies | Text file with one proxy per line (`host:port` or `login:password@host:port`) |
| Cookies folder | Folder with one `.txt` file per account; each file contains the raw `Cookie:` header copied from the browser |
| Messages per account | Upper bound of listings to contact from each account per run |

## Message Placeholders

The message field supports placeholders that are replaced with data parsed from each listing:

| Placeholder | Description |
|---|---|
| `{name}` | Seller's display name |
| `{title}` | Listing title |

Example:
```
Hi {name}, is the "{title}" still available?
```

Placeholders are optional — a plain message without any `{...}` works fine too.

## Cookies

Each account is stored in its own `.txt` file inside the cookies folder. The file must contain the complete `Cookie:` header as a single line (DevTools → Network → any request → Request headers → `cookie:`). The filename (without extension) becomes the account name in logs.

The loader extracts the Auth0 client id from the `auth0.<client_id>.is.authenticated` cookie key and uses it in the PKCE login flow.

## Building a Standalone Executable

```bash
pip install pyinstaller
pyinstaller --onefile --windowed main.py
```

After building, the `settings/` directory is created next to the `.exe`.
