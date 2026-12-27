"""Schwab login: the authenticated schwab-py client, and a command to create the login token.

  python3 schwab_client.py --login     log in by hand in a terminal and write the token file

Settings come from the environment or from .env (see .env.example): SCHWAB_API_KEY,
SCHWAB_APP_SECRET, SCHWAB_CALLBACK_URL, SCHWAB_TOKEN_PATH. Keys, codes and tokens are never printed.
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import config as C

DEFAULT_CALLBACK_URL = "https://127.0.0.1:8182"


class SchwabClientError(Exception):
    """Base class for login errors."""


class StaleTokenError(SchwabClientError):
    """The saved login no longer works (Schwab refresh tokens last 7 days)."""


def settings() -> dict:
    """The four Schwab settings. api_key and app_secret are None when unset."""
    C.load_env()
    tok = Path(os.environ.get("SCHWAB_TOKEN_PATH") or "token.json").expanduser()
    return {"api_key": os.environ.get("SCHWAB_API_KEY"), "app_secret": os.environ.get("SCHWAB_APP_SECRET"),
            "callback_url": os.environ.get("SCHWAB_CALLBACK_URL") or DEFAULT_CALLBACK_URL,
            "token_path": tok if tok.is_absolute() else (C.HERE / tok).resolve()}


def _read_inner_token(token_path: Path) -> dict:
    """The inner 'token' dict of the token file, or {} on any failure. schwab-py writes
    {creation_timestamp, token: {access_token, refresh_token, expires_at, ...}}."""
    try:
        outer = json.loads(token_path.read_text())
    except (OSError, ValueError):
        return {}
    inner = outer.get("token") if isinstance(outer, dict) else None
    return inner if isinstance(inner, dict) else {}


def persist_refresh_token_if_missing(client, token_path: Path) -> str:
    """After a login, check that the refresh token reached the file; if not, write it from the live session.

    Returns "ok-on-disk", "recovered", "not-in-session" (Schwab did not issue one) or "no-session"."""
    if _read_inner_token(token_path).get("refresh_token"):
        return "ok-on-disk"
    session = getattr(client, "session", None)
    if session is None or not hasattr(session, "token"):
        return "no-session"
    try:
        session_token = dict(session.token)
    except (TypeError, ValueError):
        return "no-session"
    if not session_token.get("refresh_token"):
        return "not-in-session"
    try:
        outer = json.loads(token_path.read_text())
        if not isinstance(outer, dict):
            outer = {}
    except (OSError, ValueError):
        outer = {}
    outer.setdefault("creation_timestamp", int(datetime.now(tz=timezone.utc).timestamp()))
    inner = outer.get("token") if isinstance(outer.get("token"), dict) else {}
    inner.update(session_token)
    outer["token"] = inner
    tmp = token_path.with_suffix(token_path.suffix + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(outer, f, indent=2)
    tmp.replace(token_path)
    return "recovered"


def patch_auth_scope(scope: str = "readonly") -> None:
    """Make schwab-py ask for `scope` when it logs in.

    The pinned schwab-py builds its OAuth2Client with no scope. Schwab then issues an access token
    without a refresh token, and the login dies after about 30 minutes instead of 7 days. Replacing the
    class with one that defaults the scope fixes that. Safe to call more than once."""
    import schwab.auth as A
    from authlib.integrations.httpx_client import OAuth2Client
    if getattr(A.OAuth2Client, "_scope_patched", False):
        return

    class ScopedOAuth2Client(OAuth2Client):
        _scope_patched = True

        def __init__(self, *args, **kwargs):
            kwargs.setdefault("scope", scope)
            super().__init__(*args, **kwargs)

    A.OAuth2Client = ScopedOAuth2Client


def _require_keys(s: dict) -> None:
    if not s["api_key"] or not s["app_secret"]:
        raise SchwabClientError("SCHWAB_API_KEY and SCHWAB_APP_SECRET must be set (see .env.example)")


def get_client():
    """An authenticated schwab-py client from the saved token file. Never starts a login by itself."""
    s = settings()
    _require_keys(s)
    tok = s["token_path"]
    if not tok.exists():
        raise SchwabClientError(f"Schwab token file missing at {tok}. Log in with: {C.REAUTH_CMD}")
    from schwab.auth import client_from_token_file
    try:
        return client_from_token_file(token_path=str(tok), api_key=s["api_key"], app_secret=s["app_secret"])
    except Exception as e:
        raise StaleTokenError(f"the Schwab login did not load ({type(e).__name__}). "
                              f"Log in again with: {C.REAUTH_CMD}") from e


def login() -> str:
    """Interactive login: prints a link, asks for the address the browser lands on, writes the token file.
    Returns the persist_refresh_token_if_missing status."""
    s = settings()
    _require_keys(s)
    from schwab.auth import client_from_manual_flow
    patch_auth_scope("readonly")
    tok = s["token_path"]
    tok.parent.mkdir(parents=True, exist_ok=True)
    client = client_from_manual_flow(api_key=s["api_key"], app_secret=s["app_secret"],
                                     callback_url=s["callback_url"], token_path=str(tok))
    status = persist_refresh_token_if_missing(client, tok)
    os.chmod(tok, 0o600)                             # the refresh token is readable by its owner only
    return status


def main(argv=None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args != ["--login"]:
        print("usage: python3 schwab_client.py --login")
        return 2
    try:
        status = login()
    except SchwabClientError as e:
        print(f"error: {e}")
        return 1
    if status in ("ok-on-disk", "recovered"):
        print("Schwab login saved. It lasts 7 days.")
        return 0
    print("warning: Schwab returned no refresh token, so this login works for about 30 minutes only. "
          "Check the app's settings in the Schwab developer portal, then log in again.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
