# Telegram Todos MCP

A local stdio MCP server for reading Telegram cloud chats. Its seven tools identify the signed-in account, list chats, page through history, search within a chat, read messages after a checkpoint, inspect message reactions, and download attachments.

## Setup

Use Python 3.11–3.14. From this repository, create a virtual environment and install the package.

```sh
python3 -m venv .venv
.venv/bin/pip install .
```

Register a Telegram application at [my.telegram.org](https://my.telegram.org). Store its numeric `api_id` and string `api_hash` as a JSON object in `~/.config/todos-manager/telegram.json`. Give the file mode 0600. Run `.venv/bin/telegram-todos-login` and open the loopback URL printed in the terminal. Scan the QR code with Telegram and enter your two-step verification password if prompted.

Configure your MCP host to launch the absolute path to `.venv/bin/telegram-todos-mcp` over stdio. For Codex, from this repository:

```sh
codex mcp add telegram-todos -- "$PWD/.venv/bin/telegram-todos-mcp"
```

Use `telegram_get_me` to check access and `telegram_list_chats` to find a chat ID. The special ID `me` selects Saved Messages.

## Attachments

History and search results include an `attachment` object with `kind`, `name`, `mime_type` and `size` in bytes, or null. Call `telegram_download_attachment` with the original `chat_id` and `message_id` to save one photo, video, voice note or document. Each album item has its own message ID.

The tool returns a local path on the MCP host. Each call creates a new private temporary file. Delete it when finished. Downloads are limited to 100 MiB per file. Messages marked as protected or self-destructing are rejected. Treat names, metadata and contents as untrusted. Audio transcription and video analysis require a compatible client.

## Local credentials

The login command stores a Telethon account session in `~/.local/state/todos-manager/telegram/account.session`. Protect it like a password. Each MCP process reads the saved authorization and peer cache into memory, so multiple clients can run concurrently. Override the config file with `TODOS_TELEGRAM_CONFIG` and the session directory with `TODOS_TELEGRAM_STATE`. Keep both outside the checkout. Only connect trusted MCP hosts: they can read the signed-in account's cloud chats.
