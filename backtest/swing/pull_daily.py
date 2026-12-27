"""Schwab daily history for the swing backtest (RULES_SWING.md §2).

Every name in the pinned universe (data/universe.csv) plus SPY, as far back
as Schwab serves, -> backtest/swing/data/daily/<SYM>.csv. Never the live data/cache/.

Resumable: a name with a CSV and an "ok"/"empty" manifest entry is skipped; errors are retried
on the next run. Pacing is schwab_data's own throttle (0.55 s/call) plus PAUSE_S between names.
HTTP 429: logged, 60 s back-off, stop after 10. HTTP 401: stop at once, no re-auth attempted.
The pull stops itself inside the live scanner's Schwab hours (07:50-16:00 ET on trading days);
re-run after 16:00 ET to resume.

Run from the project folder:  python3 backtest/swing/pull_daily.py [--probe SYM ...]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import time
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
SCANNER = HERE.parents[1]
sys.path.insert(0, str(SCANNER))

import schwab_data as S                                      # noqa: E402
from market_calendar import ET, is_trading_day               # noqa: E402

DATA = HERE / "data"
DAILY_DIR = DATA / "daily"
MANIFEST = DATA / "pull_manifest.json"
LOG = DATA / "pull.log"
FAILURES = DATA / "pull_failures.csv"

UNIVERSE = SCANNER / "data" / "universe.csv"     # rebuilt weekly by the live scanner: copy it to a dated
                                                  # name and point here for a study you want to repeat
EXTRA = ["SPY"]
START = dt.datetime(1985, 1, 1, tzinfo=ET)                  # Schwab's daily history starts 1985-01-02
PAUSE_S = 0.25                                              # on top of schwab_data's 0.55 s throttle
BLOCK_ET = (dt.time(7, 50), dt.time(16, 0))                  # live scanner's Schwab hours on trading days
BACKOFF_429_S = 60
MAX_429 = 10

N429 = 0


def fname(sym: str) -> str:
    return sym.replace("/", "_")


def log(msg: str):
    line = f"{dt.datetime.now(ET):%Y-%m-%d %H:%M:%S} {msg}"
    print(line, flush=True)
    DATA.mkdir(parents=True, exist_ok=True)
    with open(LOG, "a") as f:
        f.write(line + "\n")


def blocked(now: dt.datetime) -> bool:
    """True inside the live scanner's Schwab hours (07:50-16:00 ET on a trading day)."""
    now = now.astimezone(ET)
    return is_trading_day(now.date()) and BLOCK_ET[0] <= now.time() < BLOCK_ET[1]


def symbols() -> list:
    u = pd.read_csv(UNIVERSE)
    syms = list(u["schwab_symbol"])
    return syms + [s for s in EXTRA if s not in syms]


def load_manifest() -> dict:
    return json.loads(MANIFEST.read_text()) if MANIFEST.exists() else {}


def save_manifest(m: dict):
    tmp = MANIFEST.with_suffix(".tmp")
    tmp.write_text(json.dumps(m, indent=1, sort_keys=True))
    tmp.replace(MANIFEST)


def guard_429():
    """Wrap the shared client's daily-history method: each HTTP 429 is logged and followed by a
    60 s pause before schwab_data's own retry runs (backtest/pull.py pattern)."""
    c = S.client()
    orig = c.get_price_history_every_day

    def wrapped(*a, **kw):
        global N429
        r = orig(*a, **kw)
        if r.status_code == 429:
            N429 += 1
            log(f"HTTP 429 #{N429} on {a[0] if a else ''}: backing off {BACKOFF_429_S}s")
            if N429 > MAX_429:
                raise SystemExit(f"{N429} HTTP 429s this run: stopping, cache kept; re-run to resume")
            time.sleep(BACKOFF_429_S)
        return r
    wrapped.__name__ = "get_price_history_every_day"
    c.get_price_history_every_day = wrapped


def fetch(sym: str, now: dt.datetime) -> pd.DataFrame:
    return S.daily(sym, START, now)


def write_failures(m: dict):
    rows = [(s, v) for s, v in sorted(m.items()) if v.get("status") == "error"]
    with open(FAILURES, "w") as f:
        f.write("symbol,error\n")
        for s, v in rows:
            f.write(f"{s},\"{v.get('error', '')}\"\n")


def run(only: list = None):
    DAILY_DIR.mkdir(parents=True, exist_ok=True)
    m = load_manifest()
    syms = only or symbols()
    todo = [s for s in syms if only or m.get(s, {}).get("status") not in ("ok", "empty")
            or not (DAILY_DIR / f"{fname(s)}.csv").exists()]
    log(f"swing daily pull: {len(syms)} symbols, {len(todo)} to fetch, start {START.date()}")
    guard_429()
    t0 = time.monotonic()
    for k, s in enumerate(todo, 1):
        now = dt.datetime.now(ET)
        if blocked(now):
            save_manifest(m)
            write_failures(m)
            log(f"stopping at {k - 1}/{len(todo)}: inside the live scanner's Schwab hours; resume after 16:00 ET")
            return
        try:
            df = fetch(s, now)
        except S.SchwabError as e:
            m[s] = {"status": "error", "error": str(e), "at": now.isoformat(timespec="seconds")}
            log(f"{s} error {e}")
            if "HTTP 401" in str(e):
                save_manifest(m)
                write_failures(m)
                raise SystemExit(f"Schwab {e}: stopping, cache kept, no re-auth attempted")
            continue
        p = DAILY_DIR / f"{fname(s)}.csv"
        tmp = p.with_suffix(".tmp")
        df.to_csv(tmp)
        tmp.replace(p)
        m[s] = {"status": "ok" if len(df) else "empty", "rows": len(df),
                "first": str(df.index[0].date()) if len(df) else None,
                "last": str(df.index[-1].date()) if len(df) else None,
                "at": now.isoformat(timespec="seconds")}
        if k % 100 == 0:
            save_manifest(m)
            log(f"{k}/{len(todo)} ({time.monotonic() - t0:.0f}s)")
        time.sleep(PAUSE_S)
    save_manifest(m)
    write_failures(m)
    n_err = sum(1 for v in m.values() if v.get("status") == "error")
    log(f"done {len(todo)} in {time.monotonic() - t0:.0f}s; errors in manifest: {n_err}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--probe", nargs="*", help="fetch only these symbols (still cached)")
    a = ap.parse_args()
    if blocked(dt.datetime.now(ET)):
        raise SystemExit("inside the live scanner's Schwab hours (07:50-16:00 ET, trading day); run after 16:00 ET")
    run(a.probe or None)


if __name__ == "__main__":
    main()
