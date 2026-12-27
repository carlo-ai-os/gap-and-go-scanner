"""High-impact USD events from the ForexFactory weekly JSON (free, no key needed).

A tag, never a block: "⚠ FOMC Statement in 25 min" from 30 min before an event to 15 min
after. The weekly feed is cached 4 h (it rate-limits with 429); a failed fetch falls back to
the last cache. Every fetched event is also merged into data/econ_events_archive.json so a
later replay of a past week can still be tagged.
"""
from __future__ import annotations

import datetime as dt
import json
import time

import config as C
from market_calendar import ET

CACHE_FILE = C.CACHE / "ff_calendar_thisweek.json"
ARCHIVE_FILE = C.DATA / "econ_events_archive.json"
WEEKS_FILE = C.DATA / "econ_weeks_covered.json"   # Mondays the RAW feed covered


def _keep(e: dict) -> bool:
    return e.get("country") == C.NEWS_COUNTRY and e.get("impact") == C.NEWS_IMPACT


def fetch(now: float = None) -> tuple:
    """(events, note). Never raises."""
    now = now or time.time()
    cached = None
    try:
        cached = json.loads(CACHE_FILE.read_text())
        if now - cached["fetched_at"] < C.FF_CACHE_HOURS * 3600:
            return cached["events"], "cache"
    except Exception:
        pass
    try:
        import requests
        r = requests.get(C.FF_CALENDAR_URL, timeout=15, headers={"User-Agent": "Mozilla/5.0"})
        r.raise_for_status()
        events = r.json()
        CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        CACHE_FILE.write_text(json.dumps({"fetched_at": now, "events": events}))
        _archive(events)
        _note_weeks(events)
        return events, "live"
    except Exception as e:
        if cached:
            return cached["events"], f"stale cache ({type(e).__name__})"
        return [], f"calendar unavailable ({type(e).__name__})"


def _archive(events: list) -> None:
    try:
        old = json.loads(ARCHIVE_FILE.read_text()) if ARCHIVE_FILE.exists() else []
    except Exception:
        old = []
    seen = {(e["date"], e["title"], e["country"]) for e in old}
    for e in events:
        k = (e.get("date"), e.get("title"), e.get("country"))
        if k not in seen and _keep(e):
            old.append(e)
            seen.add(k)
    ARCHIVE_FILE.write_text(json.dumps(sorted(old, key=lambda e: e["date"]), indent=0))


def _weeks_of(events: list) -> set:
    out = set()
    for e in events:
        try:
            d = dt.datetime.fromisoformat(e["date"]).astimezone(ET).date()
        except Exception:
            continue
        out.add((d - dt.timedelta(days=d.weekday())).isoformat())
    return out


def _note_weeks(events: list) -> None:
    try:
        old = set(json.loads(WEEKS_FILE.read_text())) if WEEKS_FILE.exists() else set()
    except Exception:
        old = set()
    WEEKS_FILE.write_text(json.dumps(sorted(old | _weeks_of(events))))


def covered_weeks() -> set:
    """Mondays (ISO dates) of every week the raw feed covered, any country or impact."""
    weeks = set()
    try:
        weeks |= set(json.loads(WEEKS_FILE.read_text())) if WEEKS_FILE.exists() else set()
    except Exception:
        pass
    try:
        weeks |= _weeks_of(json.loads(CACHE_FILE.read_text())["events"])
    except Exception:
        pass
    return weeks


def all_events() -> tuple:
    """Feed + archive, high-impact USD only, de-duplicated."""
    events, note = fetch()
    try:
        arch = json.loads(ARCHIVE_FILE.read_text()) if ARCHIVE_FILE.exists() else []
    except Exception:
        arch = []
    seen, out = set(), []
    for e in list(events) + arch:
        k = (e.get("date"), e.get("title"))
        if _keep(e) and k not in seen:
            seen.add(k)
            out.append(e)
    return out, note


def tags(at: dt.datetime, events: list) -> list:
    """Tags for high-impact USD events with event-30min <= at <= event+15min. Pure."""
    out = []
    for e in events:
        if not _keep(e):
            continue
        try:
            t = dt.datetime.fromisoformat(e["date"]).astimezone(ET)
        except Exception:
            continue
        mins = (t - at).total_seconds() / 60.0
        if -C.NEWS_TAG_AFTER_MIN <= mins <= C.NEWS_TAG_BEFORE_MIN:
            m = int(round(abs(mins)))
            when = "now" if m == 0 else (f"in {m} min" if mins > 0 else f"{m} min ago")
            out.append(f"⚠ {e['title']} {when} ({t:%H:%M} ET)")
    return out


def covers(day: dt.date, events: list, weeks=None) -> bool:
    """True when the week of `day` is known: in `weeks` (the raw feed's weeks, so a week with
    no high-impact USD event still counts), or when `events` holds anything from that week."""
    monday = day - dt.timedelta(days=day.weekday())
    if weeks and monday.isoformat() in weeks:
        return True
    for e in events:
        try:
            d = dt.datetime.fromisoformat(e["date"]).astimezone(ET).date()
        except Exception:
            continue
        if monday <= d < monday + dt.timedelta(days=7):
            return True
    return False
