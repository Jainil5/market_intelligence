"""Notifications. Each is saved first, then shown on the laptop and, only if turned on, sent to Telegram."""

import logging
import os
import platform
import shutil
import sqlite3
import subprocess
from datetime import UTC, datetime, timedelta

import httpx
import keyring
from keyring.errors import KeyringError

from engine import config, database

log = logging.getLogger(__name__)
logging.getLogger("httpx").setLevel(logging.WARNING)  # it logs addresses, and Telegram's contains the bot token

SERVICE = "market-intelligence"
RETRY_FOR = timedelta(hours=24)


class TelegramError(RuntimeError):
    pass


def queue(db: sqlite3.Connection, kind: str, title: str, text: str, key: str | None = None) -> bool:
    """Save a notification inside the caller's transaction. The same `key` is only ever saved once."""
    return db.execute("INSERT OR IGNORE INTO notifications (kind,title,text,key,created_at) VALUES (?,?,?,?,?)",
                      (kind, title, text, key, database.now())).rowcount > 0


def latest(limit: int = 50) -> list[dict]:
    return database.rows("SELECT id,kind,title,text,created_at,telegram_at FROM notifications "
                         "ORDER BY id DESC LIMIT ?", (limit,))


def deliver() -> None:
    """Send whatever is waiting. A failed Telegram message is tried again for a day."""
    since = (datetime.now(UTC) - RETRY_FOR).isoformat(timespec="seconds")
    chat = telegram_chat()
    for n in database.rows("SELECT * FROM notifications WHERE created_at >= ? AND "
                           "(laptop_at IS NULL OR (? IS NOT NULL AND telegram_at IS NULL)) ORDER BY id", (since, chat)):
        if not n["laptop_at"]:
            _mark(n["id"], "laptop_at")  # first, so a crash can never cause a loop of pop-ups
            if problem := popup(n["title"], n["text"]):
                log.info("%s The message is on the Alerts page.", problem)
        # Turning Telegram on must not send what was saved before.
        if chat and not n["telegram_at"] and n["created_at"] >= _setting("telegram_since"):
            try:
                send_telegram(f"{n['title']}\n\n{n['text']}", chat)
                _mark(n["id"], "telegram_at")
            except TelegramError as e:
                log.warning("%s", e)
                chat = None


def _mark(notification_id: int, column: str) -> None:
    with database.connect() as db:
        db.execute(f"UPDATE notifications SET {column} = ? WHERE id = ?", (database.now(), notification_id))


def popup(title: str, text: str) -> str | None:
    """Show it on this computer. Returns what went wrong, or None.

    The words are passed as data, never as part of a script."""
    text = text if len(text) < 240 else text[:237] + "…"
    env = {**os.environ, "MI_TITLE": title, "MI_TEXT": text}
    system = platform.system()
    if system == "Darwin":
        command = ["osascript", "-e", "on run a", "-e", "display notification (item 2 of a) with title (item 1 of a)",
                   "-e", "end run", title, text]
    elif system == "Windows":
        command = ["powershell", "-NoProfile", "-Command",
                   "Add-Type -AssemblyName System.Windows.Forms,System.Drawing;"
                   "$n = New-Object System.Windows.Forms.NotifyIcon;"
                   "$n.Icon = [System.Drawing.SystemIcons]::Information; $n.Visible = $true;"
                   "$n.ShowBalloonTip(10000, $env:MI_TITLE, $env:MI_TEXT, 'Info'); Start-Sleep 10; $n.Dispose()"]
    else:
        command = ["notify-send", "--app-name=Market Intelligence", "--", title, text]
    if not shutil.which(command[0]):
        return f"This computer has no pop-up tool ({command[0]})."
    try:
        subprocess.run(command, env=env, timeout=30, capture_output=True, check=True)
    except (OSError, subprocess.SubprocessError) as e:
        return f"The pop-up could not be shown ({type(e).__name__})."
    return None


# --- Telegram: off until the user turns it on, because it sends data off the laptop ---

def _setting(key: str) -> str | None:
    found = database.rows("SELECT value FROM settings WHERE key = ?", (key,))
    return found[0]["value"] if found else None


def telegram_chat() -> str | None:
    return None if config.is_demo() else _setting("telegram_chat")


def _token() -> str:
    try:
        token = keyring.get_password(SERVICE, "telegram")
    except KeyringError as e:
        raise TelegramError("The laptop's password store is not available") from e
    if not token:
        raise TelegramError("No Telegram token saved. Run: mi telegram on")
    return token


def _call(token: str, method: str, body: dict) -> dict:
    # Never include the address in an error: it contains the token.
    try:
        response = httpx.post(f"https://api.telegram.org/bot{token}/{method}", json=body, timeout=15)
        data = response.json()
    except (httpx.HTTPError, httpx.InvalidURL, ValueError) as e:
        raise TelegramError(f"Telegram could not be reached ({type(e).__name__})") from None
    if not data.get("ok"):
        raise TelegramError(f"Telegram refused: {data.get('description', 'unknown reason')}")
    return data["result"]


def send_telegram(text: str, chat: str) -> None:
    _call(_token(), "sendMessage", {
        "chat_id": chat, "text": text[:4000], "link_preview_options": {"is_disabled": True}})


def telegram_works(chat: str) -> None:
    """Raises TelegramError if the bot cannot see the chat. Sends no message."""
    _call(_token(), "getChat", {"chat_id": chat})


def telegram_on(token: str, code: str) -> str:
    """Connect to the chat that sent `code` to the bot. Returns that chat's name.

    The code proves the chat is the user's: anyone can find a bot and write to it.
    """
    for update in reversed(_call(token, "getUpdates", {"timeout": 0})):
        message = update.get("message") or {}
        if message.get("text", "").strip() == code and message["chat"]["type"] == "private":
            chat = message["chat"]
            break
    else:
        raise TelegramError(f"The bot has not received {code}. Send it that code, then try again.")
    try:
        keyring.set_password(SERVICE, "telegram", token)
    except KeyringError as e:
        raise TelegramError("The laptop's password store is not available, so the token was not saved") from e
    with database.connect() as db:
        db.executemany("INSERT OR REPLACE INTO settings VALUES (?,?)",
                       [("telegram_chat", str(chat["id"])), ("telegram_since", database.now())])
    return chat.get("first_name", "you")


def telegram_off() -> None:
    with database.connect() as db:
        db.execute("DELETE FROM settings WHERE key IN ('telegram_chat', 'telegram_since')")
    try:
        if keyring.get_password(SERVICE, "telegram"):
            keyring.delete_password(SERVICE, "telegram")
    except KeyringError as e:
        raise TelegramError("Telegram is off, but the saved token could not be removed") from e
