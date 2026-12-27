"""Backtest data pull: Schwab only, cached under backtest/data/, re-runnable (RULES.md §2, A1, A2).
Edit WINDOW_START, DAILY_START and M5_START before a new study: Schwab keeps only the most recent
~40,000 five-minute candles per symbol.

Stages (each skips what is already cached, so a re-run only fetches what is missing):
  daily     daily bars for every name in data/universe.csv, plus SPY and QQQ
            -> backtest/data/daily/<SYM>.csv
  gaps      gap days from the daily bars: daily open >= 3% above the prior close, from
            WINDOW_START to the last full trading day (the >= 5% cells are a subset)
            -> backtest/data/gapdays.csv
  intraday  5-min extended-hours bars for every gap symbol, plus SPY and QQQ: ONE call per
            symbol covering M5_START..now (Schwab keeps ~40,000 5-min candles, so busy names
            start later than thin ones; older requests come back empty and are not retried)
            -> backtest/data/m5/<SYM>.pkl.gz
  probe     whether get_instruments FUNDAMENTAL carries an earnings date (A1 overnight rule)
            -> backtest/data/earnings_probe.json

Uses schwab_data's client, throttle and retries (imported, not forked). Read-only market data.
Never passes need_extended_hours_data=False. 10/15-min bars are tabled (A2): none are pulled.

  python3 backtest/pull.py            # all stages
  python3 backtest/pull.py --stage gaps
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
sys.path.insert(0, str(HERE.parent))

import schwab_data as S                     # noqa: E402
from market_calendar import ET, is_trading_day, previous_trading_day  # noqa: E402

DATA = HERE / "data"
DAILY_DIR = DATA / "daily"
M5_DIR = DATA / "m5"
GAPDAYS = DATA / "gapdays.csv"
MANIFEST = DATA / "pull_manifest.json"
LOG = DATA / "pull.log"

UNIVERSE = HERE.parent / "data" / "universe.csv"   # the live scanner rebuilds this file weekly: for a study
                                                   # you want to repeat, copy it to a dated name and point here
INDEXES = ["SPY", "QQQ"]
DAILY_START = dt.datetime(2024, 10, 1, tzinfo=ET)     # >= 260 sessions before WINDOW_START: SMA200 + 60-session high
WINDOW_START = dt.date(2026, 4, 9)                    # the window every name has on 5-min bars
BUILD_END = dt.date(2026, 8, 31)                      # bt.BUILD's last day (RULES.md §3)
M5_START = dt.datetime(2026, 3, 15, tzinfo=ET)        # one call from here to now per gap symbol
GAP_PRESCREEN_PCT = 3.0                               # RULES.md §2: daily open >= 3% above the prior close
BACKOFF_429_S = 60                                    # on any 429, wait >= 60 s before resuming
MAX_429 = 10                                          # more than this many 429s in one run -> stop, keep the cache


N429 = 0


class Stop429(SystemExit):
    pass


def guard_429():
    """Wrap the shared client's read-only price-history methods: every HTTP 429 is logged and
    followed by a 60 s pause before schwab_data's own retry runs. Pacing stays schwab_data's
    0.55 s throttle. Too many 429s stop the pull; the cache is kept."""
    c = S.client()
    for name in ("get_price_history_every_day", "get_price_history_every_five_minutes"):
        orig = getattr(c, name)

        def wrapped(*a, _orig=orig, _name=name, **kw):
            global N429
            r = _orig(*a, **kw)
            if r.status_code == 429:
                N429 += 1
                log(f"HTTP 429 #{N429} on {_name} {a[0] if a else ''}: backing off {BACKOFF_429_S}s")
                if N429 > MAX_429:
                    raise Stop429(f"{N429} HTTP 429s this run: stopping, cache kept; re-run to resume")
                time.sleep(BACKOFF_429_S)
            return r
        wrapped.__name__ = name
        setattr(c, name, wrapped)


def fname(sym: str) -> str:
    return sym.replace("/", "_")


def log(msg: str):
    line = f"{dt.datetime.now(ET):%Y-%m-%d %H:%M:%S} {msg}"
    print(line, flush=True)
    DATA.mkdir(parents=True, exist_ok=True)
    with open(LOG, "a") as f:
        f.write(line + "\n")


def load_manifest() -> dict:
    if MANIFEST.exists():
        return json.loads(MANIFEST.read_text())
    return {"daily": {}, "m5": {}}


def save_manifest(m: dict):
    tmp = MANIFEST.with_suffix(".tmp")
    tmp.write_text(json.dumps(m, indent=1, sort_keys=True))
    tmp.replace(MANIFEST)


DEV_N = 100                                           # (a) the largest NASDAQ names
DEV_EXTRA = []                                        # (b) optional: tickers you want in the dev subset
MOMO_MIN_CAP = 2_000_000_000                          # (c) momentum mid-caps: cap >= $2B ...
MOMO_MIN_ADR = 4.0                                    # ... and ADR(20) > 4%
MOMO_ADR_END = dt.date(2026, 4, 8)                    # ADR over the 20 sessions ending here: before the window
MOMO_N = 150
DEV_FILE = DATA / "dev_subset.json"


def adr20(sym: str) -> float:
    d = read_daily(sym)
    d = d[d.index <= pd.Timestamp(MOMO_ADR_END)].tail(20)
    if len(d) < 20:
        return float("nan")
    return float(((d["high"] / d["low"] - 1) * 100).mean())


def build_dev_subset() -> dict:
    """The dev subset, a small universe for building and debugging: the de-duplicated union of
    (a) the top 100 NASDAQ-listed names by market_cap in data/universe.csv ("NDX-100 proxy";
        Schwab has no index list, so this is not the official Nasdaq-100);
    (b) the names in DEV_EXTRA, minus any not in the universe;
    (c) the top 150 by ADR(20) among names with market cap >= $2B and ADR(20) > 4%, ADR(20) =
        mean(high/low - 1) over the 20 sessions ending MOMO_ADR_END (before the window; today's cap).
    Needs the daily stage done. Written to backtest/data/dev_subset.json."""
    u = pd.read_csv(UNIVERSE, dtype=str).assign(mc=lambda x: x["market_cap"].astype(float))
    a = list(u[u["exchange"] == "NASDAQ"].sort_values("mc", ascending=False)["schwab_symbol"].head(DEV_N))
    inu = set(u["schwab_symbol"])
    b = [s for s in DEV_EXTRA if s in inu]
    skips = [s for s in DEV_EXTRA if s not in inu]
    big = u[u["mc"] >= MOMO_MIN_CAP]
    adr = [(s, adr20(s)) for s in big["schwab_symbol"]]
    no_hist = sorted(s for s, x in adr if x != x)
    c = [s for s, x in sorted(((s, x) for s, x in adr if x == x and x > MOMO_MIN_ADR), key=lambda t: -t[1])][:MOMO_N]
    union = list(dict.fromkeys(a + b + c))
    doc = {"built": dt.datetime.now(ET).isoformat(), "a_ndx100_proxy": a, "b_extra": b,
           "b_skipped_not_in_universe": skips, "c_momentum_midcaps": c,
           "c_rule": f"cap >= {MOMO_MIN_CAP:,}, ADR(20) > {MOMO_MIN_ADR}% over 20 sessions ending {MOMO_ADR_END}, top {MOMO_N}",
           "c_eligible_count": sum(1 for _, x in adr if x == x and x > MOMO_MIN_ADR),
           "c_no_adr_history": no_hist, "union": union,
           "sizes": {"a": len(a), "b": len(b), "c": len(c), "union": len(union)}}
    tmp = DEV_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, indent=1))
    tmp.replace(DEV_FILE)
    log(f"dev subset: a {len(a)} + b {len(b)} (skipped {skips}) + c {len(c)} "
        f"({doc['c_eligible_count']} eligible, {len(no_hist)} without 20 sessions of history) -> union {len(union)}")
    return doc


def dev_symbols() -> list:
    if not DEV_FILE.exists():
        build_dev_subset()
    return json.loads(DEV_FILE.read_text())["union"]


def universe_symbols() -> list:
    u = pd.read_csv(UNIVERSE, dtype=str)
    return list(u["schwab_symbol"])


def last_full_day(now: dt.datetime) -> dt.date:
    """The last trading day whose session has fully closed (RULES.md §3 sealed end)."""
    d = now.date()
    if is_trading_day(d) and now.time() >= dt.time(20, 0):
        return d
    return previous_trading_day(d)


# ----------------------------------------------------------------- stages

def stage_daily(now: dt.datetime):
    DAILY_DIR.mkdir(parents=True, exist_ok=True)
    m = load_manifest()
    syms = universe_symbols() + [s for s in INDEXES if s not in universe_symbols()]
    todo = [s for s in syms if not (DAILY_DIR / f"{fname(s)}.csv").exists()]
    log(f"daily: {len(syms)} symbols, {len(todo)} to fetch")
    t0 = time.monotonic()
    for k, s in enumerate(todo, 1):
        try:
            df = S.daily(s, DAILY_START, now)
        except S.SchwabError as e:
            m["daily"][s] = f"error: {e}"
            log(f"daily {s} error {e}")
            if "HTTP 401" in str(e) or "HTTP 429" in str(e):
                save_manifest(m)
                raise SystemExit(f"Schwab {e}: stopping, cache kept, no re-auth attempted")
            continue
        p = DAILY_DIR / f"{fname(s)}.csv"
        tmp = p.with_suffix(".tmp")
        df.to_csv(tmp)
        tmp.replace(p)
        m["daily"][s] = f"ok {len(df)} rows" if len(df) else "empty"
        if k % 100 == 0:
            save_manifest(m)
            log(f"daily {k}/{len(todo)} ({time.monotonic() - t0:.0f}s)")
    save_manifest(m)
    log(f"daily done ({time.monotonic() - t0:.0f}s)")


def read_daily(sym: str) -> pd.DataFrame:
    p = DAILY_DIR / f"{fname(sym)}.csv"
    if not p.exists():
        return pd.DataFrame(columns=["open", "high", "low", "close", "volume"])
    return pd.read_csv(p, index_col=0, parse_dates=True)


def gap_days(sym: str, d: pd.DataFrame, end: dt.date) -> list:
    """Rows (symbol, date, prior_close, open, gap_pct) for daily open >= 3% above the prior close."""
    if len(d) < 2:
        return []
    pc = d["close"].shift(1)
    g = (d["open"] - pc) / pc * 100.0
    sel = (g >= GAP_PRESCREEN_PCT) & (d.index >= pd.Timestamp(WINDOW_START)) & (d.index <= pd.Timestamp(end))
    return [(sym, ix.date().isoformat(), float(pc[ix]), float(d.loc[ix, "open"]), round(float(g[ix]), 4))
            for ix in d.index[sel]]


def stage_gaps(now: dt.datetime):
    end = last_full_day(now)
    rows = []
    for s in universe_symbols():
        rows += gap_days(s, read_daily(s), end)
    df = pd.DataFrame(rows, columns=["symbol", "date", "prior_close", "open", "gap_pct"])
    df = df.sort_values(["date", "symbol"]).reset_index(drop=True)
    tmp = GAPDAYS.with_suffix(".tmp")
    df.to_csv(tmp, index=False)
    tmp.replace(GAPDAYS)
    doc = build_dev_subset()
    dv = df[df["symbol"].isin(set(doc["union"])) & (df["date"] <= BUILD_END.isoformat())]
    log(f"dev subset gap days >= 3% in the build window {WINDOW_START}..{BUILD_END}: {len(dv)} "
        f"on {dv['symbol'].nunique()} symbols (>= 5%: {int((dv['gap_pct'] >= 5).sum())})")
    log(f"gaps: {len(df)} gap days >= {GAP_PRESCREEN_PCT}% on {df['symbol'].nunique()} symbols, "
        f"{WINDOW_START}..{end}; >= 5%: {int((df['gap_pct'] >= 5).sum())}")


def stage_intraday(now: dt.datetime):
    M5_DIR.mkdir(parents=True, exist_ok=True)
    m = load_manifest()
    g = pd.read_csv(GAPDAYS, dtype={"symbol": str})
    gs = set(g["symbol"]) - set(INDEXES)
    dev = [s for s in dev_symbols() if s in gs]                  # dev subset first
    syms = INDEXES + dev + sorted(gs - set(dev))
    todo = [s for s in syms if not (M5_DIR / f"{fname(s)}.pkl.gz").exists()]
    log(f"intraday: {len(syms)} symbols, {len(todo)} to fetch")
    t0 = time.monotonic()
    for k, s in enumerate(todo, 1):
        try:
            b = S.intraday(s, M5_START, now)          # extended hours (schwab_data never turns them off)
        except S.SchwabError as e:
            m["m5"][s] = f"error: {e}"
            log(f"m5 {s} error {e}")
            if "HTTP 401" in str(e) or "HTTP 429" in str(e):
                save_manifest(m)
                raise SystemExit(f"Schwab {e}: stopping, cache kept, no re-auth attempted")
            continue
        p = M5_DIR / f"{fname(s)}.pkl.gz"
        tmp = M5_DIR / f"{fname(s)}.tmp.pkl.gz"
        b.to_pickle(tmp, compression="gzip")
        tmp.replace(p)
        m["m5"][s] = (f"ok {len(b)} bars {b.index[0]:%Y-%m-%d %H:%M}..{b.index[-1]:%Y-%m-%d %H:%M}"
                      if len(b) else "empty")
        if k % 50 == 0:
            save_manifest(m)
            log(f"m5 {k}/{len(todo)} ({time.monotonic() - t0:.0f}s)")
    save_manifest(m)
    log(f"intraday done ({time.monotonic() - t0:.0f}s)")


def stage_probe():
    """A1: the overnight hold excludes earnings nights only if Schwab carries an earnings date."""
    c = S.client()
    j = S._call(c.get_instruments, ["AAPL", "NVDA", "MU"], c.Instrument.Projection.FUNDAMENTAL)
    keys = sorted({k for ins in j.get("instruments", []) for k in (ins.get("fundamental") or {})})
    hits = [k for k in keys if "earn" in k.lower() or "report" in k.lower()]
    doc = {"probed": dt.datetime.now(ET).isoformat(), "fundamental_keys": keys, "earnings_keys": hits,
           "verdict": ("earnings date present" if hits else
                       "no earnings date in get_instruments FUNDAMENTAL: no earnings rule (A1)")}
    (DATA / "earnings_probe.json").write_text(json.dumps(doc, indent=1))
    log(f"probe: {doc['verdict']}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", choices=["all", "daily", "gaps", "intraday", "probe"], default="all")
    a = ap.parse_args()
    now = dt.datetime.now(ET)
    DATA.mkdir(parents=True, exist_ok=True)
    guard_429()
    try:
        run(a, now)
    finally:
        log(f"HTTP 429 count this run: {N429}")


def run(a, now):
    if a.stage in ("all", "probe"):
        stage_probe()
    if a.stage in ("all", "daily"):
        stage_daily(now)
    if a.stage in ("all", "gaps"):
        stage_gaps(now)
    if a.stage in ("all", "intraday"):
        stage_intraday(now)


if __name__ == "__main__":
    main()
