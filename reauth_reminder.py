"""Weekly Schwab login reminder with a fresh login link.

Run it on the weekend (launchd template: Saturday 09:00 local time): a login lasts 7 days, so a
weekend login covers the whole trading week. It builds a Schwab login URL (scope=readonly, so
Schwab issues a refresh token; see schwab_client.patch_auth_scope), saves the
OAuth state + callback to data/reauth_context.json (chmod 600) and sends Telegram: the token
age, the link, and the one command that finishes the login (reauth_finish.py).

schwab-py 0.0.0a25 (pinned) has no get_auth_context / client_from_received_url, so this
does the same two steps with authlib's OAuth2Client, as schwab.auth.client_from_manual_flow does.

  python3 reauth_reminder.py --now        build a fresh link and send it now
  python3 reauth_reminder.py --dry-run    print the message (app key masked), send nothing
"""
from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import config as C  # noqa: E402
import health  # noqa: E402
import notify  # noqa: E402

AUTHORIZE_URL = "https://api.schwabapi.com/v1/oauth/authorize"
CONTEXT = C.DATA / "reauth_context.json"
FINISH_CMD = C.shell_command("reauth_finish.py", '"<paste the 127.0.0.1 address you land on>"')


class ContextError(RuntimeError):
    pass


def oauth_client(api_key: str, callback_url: str, state: str = None):
    """authlib OAuth2Client with scope=readonly (see schwab_client.patch_auth_scope)."""
    from authlib.integrations.httpx_client import OAuth2Client
    kw = {"redirect_uri": callback_url, "scope": "readonly"}
    if state:
        kw["state"] = state
    return OAuth2Client(api_key, **kw)


def make_login(api_key: str, callback_url: str, client_factory=oauth_client) -> tuple:
    """(authorization_url, state)."""
    return client_factory(api_key, callback_url).create_authorization_url(AUTHORIZE_URL)


def save_context(path: Path, state: str, callback_url: str, now: dt.datetime) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({"state": state, "callback_url": callback_url, "created_at": now.isoformat()}, f)
    os.chmod(tmp, 0o600)
    tmp.replace(path)


def load_context(path: Path, now: dt.datetime, max_age_hours: float = C.REAUTH_CONTEXT_MAX_AGE_HOURS) -> dict:
    fresh = "run python3 reauth_reminder.py --now for a fresh login link"
    if not path.exists():
        raise ContextError(f"no saved login context; {fresh}")
    try:
        ctx = json.loads(path.read_text())
        created = dt.datetime.fromisoformat(ctx["created_at"])
        ctx["state"], ctx["callback_url"]
    except (ValueError, KeyError, TypeError):
        raise ContextError(f"saved login context is unreadable; {fresh}")
    age_h = (now - created).total_seconds() / 3600.0
    if age_h > max_age_hours:
        raise ContextError(f"saved login link is {age_h:.0f} h old (stale); {fresh}")
    return ctx


def message(age, url: str) -> str:
    a = "unknown" if age is None else f"{age:.1f} days"
    return "\n".join([
        f"<b>Schwab re-auth</b>: token age {a} (lapses at {C.TOKEN_LAPSE_DAYS}).",
        f'1. Log in: <a href="{html.escape(url, quote=True)}">Schwab login link</a>',
        "2. After Allow, the browser lands on a 127.0.0.1 page that shows an error. That is expected: "
        "copy that page's full address.",
        "3. In a terminal, run:",
        f"<code>{notify.esc(FINISH_CMD)}</code>",
        "The address holds a one-time code that expires within minutes, so finish right away.",
        "",
        "<b>Or do it all in the terminal (ignore the link above):</b>",
        f"<code>{notify.esc(C.REAUTH_CMD)}</code>",
        "Open the link it prints, log in, Allow, then paste the full 127.0.0.1 address when it asks for it.",
    ])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--now", action="store_true", help="build and send a fresh link now (same as the scheduled run)")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    from schwab_client import settings
    env = settings()
    if not env["api_key"]:
        notify.send("<b>FAILED</b>: reauth reminder: SCHWAB_API_KEY missing (see .env.example)")
        return 2
    now = dt.datetime.now(dt.timezone.utc)
    url, state = make_login(env["api_key"], env["callback_url"])
    age = health.token_age_days(env["token_path"])
    text = message(age, url)
    if a.dry_run:
        notify.DRY_RUN = True
        notify.send(text.replace(env["api_key"], "&lt;APP_KEY&gt;"))
        return 0
    save_context(CONTEXT, state, env["callback_url"], now)
    ok = notify.send(text, "Schwab re-auth")
    print("reminder sent" if ok else "reminder not sent by Telegram (see logs/run.log); link saved")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
