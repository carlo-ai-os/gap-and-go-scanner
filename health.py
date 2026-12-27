"""Silence must mean "no setup": token-age warnings, FAILED alerts, the daily ran-line.

A Schwab login lasts 7 days: warn from day 5, pause at day 7, with the command that renews it.
"""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import config as C
import notify


def token_age_days(token_path: Path, now: dt.datetime = None):
    """Days since token.json's creation_timestamp, or None if unreadable."""
    try:
        outer = json.loads(Path(token_path).read_text())
        created = float(outer["creation_timestamp"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    now = now or dt.datetime.now(tz=dt.timezone.utc)
    return (now.timestamp() - created) / 86400.0


def token_warning(age):
    """None under 5 days; a reminder from 5 to 7; a lapsed message at 7 or more."""
    if age is None or age < C.TOKEN_WARN_DAYS:
        return None
    if age < C.TOKEN_LAPSE_DAYS:
        return (f"Schwab login is {int(age)} days old (it lapses at {C.TOKEN_LAPSE_DAYS}).\n"
                f"Run in Terminal:\n{C.REAUTH_CMD}")
    return f"Schwab login EXPIRED ({age:.1f} days), scanner paused.\nRun in Terminal:\n{C.REAUTH_CMD}"


def token_lapsed(age) -> bool:
    return age is None or age >= C.TOKEN_LAPSE_DAYS


def failed(state: dict, task: str, reason: str, now: dt.datetime, key: str = None) -> None:
    """Send 'FAILED: <task>: <reason>' at most once per FAIL_REPEAT_MINUTES per key.
    `key` is a stable reason class: counts that change run to run go in the
    message only, never in the key. Default key = task|reason."""
    key = (key or f"{task}|{reason}")[:200]
    last = state.setdefault("failed", {}).get(key)
    if last and (now - dt.datetime.fromisoformat(last)).total_seconds() < C.FAIL_REPEAT_MINUTES * 60:
        return
    state["failed"][key] = now.isoformat()
    notify.send(failed_text(task, reason), "Gap scanner FAILED")


def failed_text(task: str, reason: str) -> str:
    """🔴 heading on its own line, the reason under it, so it reads well on a phone."""
    return f"🔴 <b>FAILED</b> · {notify.esc(task)}\n{notify.esc(reason)}"


def daily_line(day: dt.date, checked: int, gappers: int, alerts: int, block: str = "") -> str:
    """The once-a-day "scanner ran" message. `block` is score_eod.eod_block's HTML (already escaped)."""
    head = (f"📊 <b>Day summary</b> · {day:%a %m/%d}\n"
            f"Scanned {checked:,}  ·  {gappers} gappers  ·  {alerts} alert{'s' if alerts != 1 else ''}")
    return head + ("\n\n" + block if block else "")
