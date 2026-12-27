"""Finish the Schwab login from the 127.0.0.1 address the browser landed on.

  python3 reauth_finish.py "<the full 127.0.0.1 address>"

Loads data/reauth_context.json (from reauth_reminder.py), exchanges the code for a token with
the scope=readonly patch from schwab_client.py, and writes the token file (SCHWAB_TOKEN_PATH) in
schwab-py's {creation_timestamp, token} format, which the token-age check reads. The old file is
backed up to token.json.bak first. Prints only "token refreshed, age 0.0 days" or an error;
never a token, code or key.
"""
from __future__ import annotations

import datetime as dt
import os
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import health  # noqa: E402
import notify  # noqa: E402
import reauth_reminder as RR  # noqa: E402


def finish(received_url: str, now: dt.datetime = None) -> str:
    now = now or dt.datetime.now(dt.timezone.utc)
    ctx = RR.load_context(RR.CONTEXT, now)          # raises ContextError with the --now advice
    from schwab_client import patch_auth_scope, persist_refresh_token_if_missing, settings
    env = settings()
    if not env["api_key"] or not env["app_secret"]:
        raise RuntimeError("SCHWAB_API_KEY / SCHWAB_APP_SECRET missing (see .env.example)")
    patch_auth_scope("readonly")
    import schwab.auth as A
    tok = env["token_path"]
    if tok.exists():
        bak = tok.with_name(tok.name + ".bak")
        shutil.copy2(tok, bak)
        os.chmod(bak, 0o600)
    oauth = A.OAuth2Client(env["api_key"], redirect_uri=ctx["callback_url"], state=ctx["state"])
    fetch = getattr(A, "__fetch_and_register_token_from_redirect")
    # strip pasted wrappers too: a "<...>" around the address puts ">" into the state value and the login is refused
    client = fetch(oauth, received_url.strip().strip("<>\"'"), env["api_key"], env["app_secret"], str(tok), None, False)
    status = persist_refresh_token_if_missing(client, tok)
    os.chmod(tok, 0o600)                             # the refresh token is readable by its owner only
    if status not in ("ok-on-disk", "recovered"):
        raise RuntimeError(f"Schwab returned no refresh token ({status}); the login works ~30 min only. "
                           "Check the app's scope in the Schwab developer portal, then retry.")
    RR.CONTEXT.unlink(missing_ok=True)               # one-shot: a used link cannot be replayed
    age = health.token_age_days(tok)
    return f"token refreshed, age {age:.1f} days"


def main() -> int:
    if len(sys.argv) != 2 or "127.0.0.1" not in sys.argv[1]:
        print('usage: reauth_finish.py "<the full https://127.0.0.1... address you landed on>"')
        return 2
    try:
        line = finish(sys.argv[1])
    except RR.ContextError as e:
        print(f"error: {e}")
        return 2
    except Exception as e:  # no str(e) from the OAuth layer: it can echo the URL with the code
        desc = getattr(e, "description", None) or getattr(e, "error", None) or ""
        msg = f"error: login not completed ({type(e).__name__}{': ' + str(desc)[:120] if desc else ''})."
        if "State" in type(e).__name__ or "state" in str(desc).lower():
            msg += " The link was replaced or is stale: run python3 reauth_reminder.py --now"
        else:
            msg += " Codes expire within minutes: run reauth_reminder.py --now and retry quickly."
        print(msg)
        return 1
    print(line)
    notify.send(f"Schwab login renewed: {notify.esc(line)}.", "Schwab re-auth")
    return 0


if __name__ == "__main__":
    sys.exit(main())
