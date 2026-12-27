"""Telegram sendMessage (HTML parse mode), falling back to a macOS notification.

HTML, not Markdown: Telegram's Markdown breaks on an underscore in a ticker or an error text. Dynamic
text goes through esc(). TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID come from the environment or from
.env (launchd does not read your shell profile).
The token is never printed or logged: errors are reported by class and HTTP status only.
"""
from __future__ import annotations

import html
import os
import subprocess

import config as C

DRY_RUN = False          # run.py sets this for --dry-run / --at: print instead of sending
_log = None              # run.py installs a logger (callable taking one string)


def set_logger(fn):
    global _log
    _log = fn


def _note(msg: str):
    if _log:
        _log(msg)


def esc(s) -> str:
    return html.escape(str(s), quote=False)


def _creds():
    try:
        C.load_env()
    except Exception:
        pass
    return os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")


MAC_SCRIPT = ["on run argv", "display notification (item 1 of argv) with title (item 2 of argv)", "end run"]


def mac_command(title: str, text: str) -> list:
    """osascript argv: the strings travel as arguments, never as AppleScript literals, so any
    character (−, ·, ⅓, ⚠, ≥) displays. Pure."""
    cmd = ["osascript"]
    for line in MAC_SCRIPT:
        cmd += ["-e", line]
    return cmd + [text[:250], title]


def mac_notify(title: str, text: str) -> bool:
    try:
        r = subprocess.run(mac_command(title, text), check=False, timeout=10, capture_output=True)
        if r.returncode != 0:
            _note(f"mac notification failed: osascript rc {r.returncode}")
            return False
        return True
    except Exception as e:
        _note(f"mac notification failed: {type(e).__name__}")
        return False


def send(html_text: str, title: str = "Gap scanner") -> bool:
    """Send one message. Returns True when Telegram accepted it."""
    if DRY_RUN:
        print("---- [dry-run: would send]\n" + html_text + "\n----")
        return True
    token, chat = _creds()
    if not token or not chat:
        _note("telegram not configured")
        mac_notify(title, _plain(html_text))
        return False
    try:
        import requests
        r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                          data=payload(chat, html_text), timeout=15)
        if r.status_code == 200 and r.json().get("ok"):
            return True
        _note(f"telegram send failed: HTTP {r.status_code}")
    except Exception as e:  # never str(e): a requests error can carry the URL, which holds the token
        _note(f"telegram send failed: {type(e).__name__}")
    mac_notify(title, _plain(html_text))
    return False


LIMIT = 4000


def payload(chat: str, html_text: str) -> dict:
    """Telegram form data. Over the limit, send plain text cut to size instead of cutting
    through an HTML tag or entity. Pure."""
    if len(html_text) <= LIMIT:
        return {"chat_id": chat, "text": html_text, "parse_mode": "HTML", "disable_web_page_preview": "true"}
    plain = _plain(html_text)
    if len(plain) > LIMIT:
        plain = plain[:LIMIT - 20] + "\n... (truncated)"
    return {"chat_id": chat, "text": plain, "disable_web_page_preview": "true"}


def _plain(h: str) -> str:
    import re
    return html.unescape(re.sub(r"<[^>]+>", "", h))
