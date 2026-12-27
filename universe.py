"""Weekly: every US-listed common stock with market cap >= $1B -> data/universe.csv (+ dated copy).

Symbols: NASDAQ Trader's nasdaqlisted.txt + otherlisted.txt. Dropped: ETFs, test issues,
NextShares, and by symbol or name: warrants, units, rights, preferreds, notes/debentures,
when-issued lines. ADRs and class shares are kept (they are listed common equity).
Market cap: Schwab get_instruments, FUNDAMENTAL projection, field fundamental.marketCap.
A name with no market cap from Schwab is dropped (fail closed) and counted.
Daily history: a name whose cached daily bars cover fewer than
UNIVERSE_MIN_SESSION_SHARE of the last UNIVERSE_THIN_WINDOW_SESSIONS sessions AND whose median
daily volume is under PM_MIN_VOLUME is dropped and named in the log. Some class shares trade a
few hundred shares on some days only; with no prior-day bar they would raise a FAILED in scanner A
every morning. Applied by the weekly build only. Judged on
data/cache/daily (uncached, empty or unreadable names are KEPT); the only Schwab calls are a
bounded refresh of last build's dropped names (UNIVERSE_THIN_REFRESH_MAX), so a name that starts
trading normally can come back.

  python3 universe.py            build and write
  python3 universe.py --dry-run  build, print counts, write nothing
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import io
import re
import sys

import pandas as pd

import config as C

NAME_DROP = re.compile(
    r"\b(warrants?|rights?|preferred|depositary shares? .*preferred|notes? due|debentures?|"
    r"when[- ]issued|subordinated|% series|trust preferred|contingent value)\b", re.I)


def parse_nasdaq(text: str) -> list:
    rows = list(csv.DictReader(io.StringIO(text), delimiter="|"))
    out = []
    for r in rows:
        sym = (r.get("Symbol") or "").strip()
        if not sym or sym.startswith("File Creation Time"):
            continue
        if r.get("Test Issue") == "Y" or r.get("ETF") == "Y" or r.get("NextShares") == "Y":
            continue
        out.append({"symbol": sym, "name": r.get("Security Name", "").strip(), "exchange": "NASDAQ"})
    return out


def parse_other(text: str) -> list:
    ex = {"A": "NYSE American", "N": "NYSE", "P": "NYSE Arca", "Z": "Cboe BZX", "V": "IEX"}
    rows = list(csv.DictReader(io.StringIO(text), delimiter="|"))
    out = []
    for r in rows:
        sym = (r.get("ACT Symbol") or "").strip()
        if not sym or sym.startswith("File Creation Time"):
            continue
        if r.get("Test Issue") == "Y" or r.get("ETF") == "Y":
            continue
        out.append({"symbol": sym, "name": r.get("Security Name", "").strip(),
                    "exchange": ex.get(r.get("Exchange", ""), r.get("Exchange", ""))})
    return out


def keep_common(row: dict) -> bool:
    sym, name = row["symbol"], row["name"]
    if "$" in sym or "^" in sym or "=" in sym or "~" in sym:      # preferreds / when-issued / test notation
        return False
    if re.search(r"\.(W|WS|U|R|RT|WI)$", sym):                    # NYSE warrant/unit/right suffixes
        return False
    if NAME_DROP.search(name):
        return False
    if re.search(r"\bunits?\b", name, re.I) and not re.search(r"common units?|partnership units?", name, re.I):
        return False                                              # SPAC units; MLP common units kept
    return True


def _vol_series(x) -> pd.Series:
    """Normalise one name's input to a volume Series indexed by session date. A DataFrame (with a
    `volume` column) or a Series of volumes keeps its values; a plain list of dates has unknown
    volume (NaN), which never counts as low (unknown is not thin)."""
    if isinstance(x, pd.DataFrame):
        v = x["volume"] if "volume" in x.columns else pd.Series(float("nan"), index=x.index)
    elif isinstance(x, pd.Series):
        v = x
    else:
        x = list(x)
        v = pd.Series(float("nan"), index=pd.DatetimeIndex(x) if x else pd.DatetimeIndex([]))
    v = pd.Series(v.to_numpy(dtype=float), index=[pd.Timestamp(d).date() for d in v.index])
    return v[~v.index.duplicated(keep="last")]


def _is_thin(v: pd.Series, sessions: list, min_share: float, window: int):
    """(thin?, bars in window, sessions in window). Coverage is judged on the last `window` sessions
, never before the name's first bar (a recent listing). Thin needs BOTH
    coverage < min_share AND median daily volume over ALL its bar days < PM_MIN_VOLUME: a name
    that trades under 20K shares a whole day can never pass the 20K premarket rule, while a liquid
    name with a cut-short history keeps its FAILED. Unknown (NaN) median is never thin."""
    first = min(v.index)
    win = [d for d in sessions if d >= first][-window:]
    if not win:
        return False, 0, 0
    have = set(v.index)
    n_bars = sum(1 for d in win if d in have)
    med = float(v.median()) if v.notna().any() else float("nan")
    low = med == med and med < C.PM_MIN_VOLUME
    return bool(low and n_bars < min_share * len(win)), n_bars, len(win)


def thin_history(data_by_sym: dict, before, min_share: float = C.UNIVERSE_MIN_SESSION_SHARE,
                 window: int = C.UNIVERSE_THIN_WINDOW_SESSIONS) -> dict:
    """{sym: (bars, sessions)} for names to drop, counted over the judged window.
    data_by_sym: {sym: daily DataFrame with `volume` | volume Series by date | list of dates};
    before: a date, or {sym: date} (each name's cache date: only sessions before it are complete).
    Sessions = the union of every name's dates (no calendar needed). See _is_thin for the rule.
    A name with no dates is NOT judged here. Pure."""
    vols = {s: _vol_series(x) for s, x in data_by_sym.items()}
    bef = before if isinstance(before, dict) else {s: before for s in vols}
    vols = {s: v[[d < bef[s] for d in v.index]] if len(v) else v for s, v in vols.items()}
    sessions = sorted(set().union(*[set(v.index) for v in vols.values()])) if vols else []
    out = {}
    for s, v in vols.items():
        if not len(v):
            continue
        thin, nb, ns = _is_thin(v, [d for d in sessions if d < bef[s]], min_share, window)
        if thin:
            out[s] = (nb, ns)
    return out


def sparse_daily(daily, before: dt.date, min_share: float = C.UNIVERSE_MIN_SESSION_SHARE,
                 window: int = C.UNIVERSE_THIN_WINDOW_SESSIONS) -> bool:
    """One name's check, for scanner A: the same
    rule as thin_history (_is_thin) against the NYSE sessions before `before`. True = a missing
    prior-day bar is thin trading, not a feed fault. Returns False (the FAILED stays, fail loud)
    for None, an empty frame, no bar before the day, no volume column, a median volume at or above
    PM_MIN_VOLUME (a liquid name with a cut-short history), or a date outside
    the calendar's years (CalendarMissing). Pure."""
    import market_calendar as M
    if daily is None or len(daily) == 0 or "volume" not in getattr(daily, "columns", []):
        return False                              # empty = unknown, FAILED stays
    v = _vol_series(daily)
    v = v[[d < before for d in v.index]]
    if not len(v):
        return False                              # no bar before the day (first-day listing, cut feed): FAILED stays
    try:
        sessions = M.trading_days_between(min(v.index), before - dt.timedelta(days=1))
    except M.CalendarMissing:
        return False
    return _is_thin(v, sessions, min_share, window)[0]


def cached_daily_dates(schwab_symbol: str):
    """(daily DataFrame incl. volume, cache date) from data/cache/daily/<SYM>.csv and its .fetched stamp, the
    files schwab_data.daily_cached writes. No network. Raises
    FileNotFoundError when the name has no cache."""
    d = C.CACHE / "daily"
    p = d / f"{schwab_symbol.replace('/', '_')}.csv"
    stamp = p.with_suffix(".fetched")
    if not p.exists() or not stamp.exists():
        raise FileNotFoundError(p.name)
    df = pd.read_csv(p, index_col=0, parse_dates=True)
    return df, dt.date.fromisoformat(stamp.read_text().strip())


LAST_DROPPED: list = []           # the last drop step's dropped schwab symbols (written to THIN_DROPPED_FILE)
LAST_SUMMARY = ""                 # the drop step's summary, added to run.py's universe run line


THIN_DROPPED_FILE = "universe_thin_dropped.json"   # data/<this>: the last written build's thin-history drops


def load_thin_dropped(log=print) -> list:
    """Last build's drops. Missing file = []. Any other wrong shape (unreadable, not a dict,
    `dropped` missing/null/not a list, non-string items) = [] plus a log line:
    a bad file never crashes the build; its names just get no refresh this week."""
    import json
    p = C.DATA / THIN_DROPPED_FILE
    if not p.exists():
        return []
    try:
        doc = json.loads(p.read_text())
    except (OSError, ValueError) as e:
        log(f"universe: {THIN_DROPPED_FILE} unreadable ({type(e).__name__}), treated as empty")
        return []
    got = doc.get("dropped") if isinstance(doc, dict) else None
    if not isinstance(got, list) or not all(isinstance(x, str) for x in got):
        log(f"universe: {THIN_DROPPED_FILE} has the wrong shape, treated as empty")
        return []
    return list(got)


def save_thin_dropped(dropped: list, built: dt.date) -> None:
    """mkdir, then tmp, then os.replace: an interrupted write leaves the old
    file whole."""
    import json
    import os
    C.DATA.mkdir(parents=True, exist_ok=True)
    p = C.DATA / THIN_DROPPED_FILE
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({"built": built.isoformat(), "dropped": list(dropped)}, indent=1))
    os.replace(tmp, p)


def drop_thin_history(kept: list, read_fn=None, log=print, refresh_fn=None, prev_dropped=(), clock=None) -> list:
    """Weekly build step: drop the thin_history() names, judged on the daily CACHE
    (read_fn(schwab_symbol) -> (dates, cache date); default cached_daily_dates), so the build never
    holds the run lock for minutes.
    Kept, and counted as unchecked: no cache file, an unreadable one, or an EMPTY one (an empty
    Schwab answer is unknown, not thin).
    Refresh: dropped names leave the universe, so nothing else refreshes their
    cache. Last build's drops (prev_dropped) still in `kept` get refresh_fn(schwab_symbol) first, at
    most UNIVERSE_THIN_REFRESH_MAX calls; a failed or over-the-cap refresh keeps the name dropped
    and is logged. Circuit breaker: the refresh stops after
    UNIVERSE_REFRESH_MAX_FAILS consecutive failures or slow answers (> UNIVERSE_REFRESH_SLOW_SECONDS),
    or once UNIVERSE_REFRESH_BUDGET_SECONDS are used; the rest stay dropped, logged. `clock` =
    time.monotonic (tests pass a fake). A name that trades normally again over the last
    UNIVERSE_THIN_WINDOW_SESSIONS sessions comes back.
    More drops than UNIVERSE_MAX_THIN_DROP of the kept names raises UniverseShrink: nothing is
    dropped, last week's file stays, run.py sends FAILED; the log says REFUSED, 0 dropped."""
    global LAST_SUMMARY, LAST_DROPPED
    read_fn = read_fn or cached_daily_dates
    syms = {r["schwab_symbol"] for r in kept}
    todo = [s for s in prev_dropped if s in syms]
    import time
    clock = clock or time.monotonic
    forced, refreshed, fails, stop = [], 0, 0, None
    t0 = clock()
    for i, s in enumerate(todo):
        if stop is None and clock() - t0 > C.UNIVERSE_REFRESH_BUDGET_SECONDS:
            stop = "time budget"
        if refresh_fn is None or i >= C.UNIVERSE_THIN_REFRESH_MAX or stop:
            forced.append(f"{s} (not refreshed{': ' + stop if stop else ''})")
            continue
        t1 = clock()
        try:
            refresh_fn(s)
            refreshed += 1
            ok = True
        except Exception as e:
            forced.append(f"{s} (refresh {type(e).__name__})")
            ok = False
        slow = clock() - t1 > C.UNIVERSE_REFRESH_SLOW_SECONDS
        fails = 0 if (ok and not slow) else fails + 1
        if fails >= C.UNIVERSE_REFRESH_MAX_FAILS:
            stop = f"breaker after {fails} failed or slow"
    dates, before, no_cache, empty, bad = {}, {}, [], [], []
    for r in kept:
        s = r["schwab_symbol"]
        try:
            ds, asof = read_fn(s)
        except FileNotFoundError:
            no_cache.append(s)
            continue
        except Exception as e:
            bad.append(f"{s} ({type(e).__name__})")
            continue
        if len(ds) == 0:
            empty.append(s)
            continue
        dates[s], before[s] = ds, asof
    thin = {s: f"{b}/{n}" for s, (b, n) in thin_history(dates, before).items()}
    for f in forced:                                  # refresh failed: stays dropped on last build's verdict
        thin.setdefault(f.split(" (")[0], f[f.index("(") + 1:-1])
    unchecked = len(no_cache) + len(empty) + len(bad)
    detail = (f"{len(dates)} checked; {unchecked} unchecked, kept ({len(no_cache)} no cache, {len(empty)} empty, "
              f"{len(bad)} unreadable); last build's drops refreshed {refreshed}/{len(todo)}")
    names = (": " + ", ".join(f"{s} {v}" for s, v in sorted(thin.items())) if thin else "")
    extra = (("; empty " + ", ".join(empty[:20]) if empty else "") + ("; unreadable " + ", ".join(bad[:20]) if bad else "")
             + ("; kept dropped without a fresh check: " + ", ".join(forced) if forced else ""))
    if kept and len(thin) > C.UNIVERSE_MAX_THIN_DROP * len(kept):
        LAST_SUMMARY = (f"thin daily history: REFUSED, 0 dropped ({len(thin)}/{len(kept)} would drop "
                        f"> {C.UNIVERSE_MAX_THIN_DROP:.0%}); {detail}")
        log(f"universe: {LAST_SUMMARY}; would drop{names or ' none'}{extra}")
        raise UniverseShrink(f"universe.csv NOT replaced: {len(thin)}/{len(kept)} names would drop for thin daily "
                             f"history (> {C.UNIVERSE_MAX_THIN_DROP:.0%})")
    LAST_SUMMARY = f"thin daily history: {len(thin)} dropped of {detail}"
    log(f"universe: {LAST_SUMMARY}" + (": dropped" + names[1:] if thin else "") + extra)
    LAST_DROPPED = sorted(thin)
    return [r for r in kept if r["schwab_symbol"] not in thin]


class UniverseShrink(RuntimeError):
    """Market-cap coverage too low to trust; universe.csv is left as it was."""


def build(dry_run: bool = False, log=print) -> list:
    import requests
    import schwab_data as S
    nl = requests.get(C.NASDAQ_LISTED_URL, timeout=30)
    ol = requests.get(C.OTHER_LISTED_URL, timeout=30)
    nl.raise_for_status(), ol.raise_for_status()
    rows = parse_nasdaq(nl.text) + parse_other(ol.text)
    n_raw = len(rows)
    rows = [r for r in rows if keep_common(r)]
    seen, uniq = set(), []
    for r in rows:
        if r["symbol"] not in seen:
            seen.add(r["symbol"])
            r["schwab_symbol"] = S.to_schwab(r["symbol"])
            uniq.append(r)
    stats = {}
    caps = S.market_caps([r["schwab_symbol"] for r in uniq], stats)
    kept, no_cap, small, non_eq = [], 0, 0, 0
    for r in uniq:
        cap, at = caps.get(r["schwab_symbol"], (None, None))
        if cap is None or cap <= 0:
            no_cap += 1
            continue
        if at and at not in ("EQUITY",):
            non_eq += 1
            continue
        if cap < C.UNIVERSE_MIN_MARKET_CAP:
            small += 1
            continue
        r["market_cap"] = int(cap)
        kept.append(r)
    kept.sort(key=lambda r: -r["market_cap"])
    log(f"universe: {n_raw} listed non-ETF lines, {len(uniq)} common after drops, "
        f"{no_cap} no market cap, {non_eq} not EQUITY, {small} under $1B, {len(kept)} kept")
    problems = []
    if uniq and no_cap > C.UNIVERSE_MAX_NO_CAP * len(uniq):
        problems.append(f"{no_cap}/{len(uniq)} names had no market cap (> {C.UNIVERSE_MAX_NO_CAP:.0%})")
    if stats.get("short"):
        problems.append(f"{len(stats['short'])} instruments batch(es) came back short: "
                        + ", ".join(f"from {s} {g}/{n}" for s, g, n in stats["short"][:5]))
    if problems:                                    # keep last week's file and fail loudly
        raise UniverseShrink("universe.csv NOT replaced: " + "; ".join(problems))
    from market_calendar import now_et
    today_et = now_et().date()
    kept = drop_thin_history(kept, log=log, refresh_fn=lambda s: S.daily_cached(s, today_et),
                             prev_dropped=load_thin_dropped(log))   # judged on the cache, plus a bounded refresh
    if not dry_run:
        save_thin_dropped(LAST_DROPPED, today_et)
        C.DATA.mkdir(parents=True, exist_ok=True)
        today = now_et().date().isoformat()          # ET date, not the local one
        for p in (C.DATA / "universe.csv", C.DATA / f"universe_{today}.csv"):
            with open(p, "w", newline="") as f:
                w = csv.DictWriter(f, fieldnames=["symbol", "schwab_symbol", "name", "exchange", "market_cap"])
                w.writeheader()
                for r in kept:
                    w.writerow({k: r[k] for k in w.fieldnames})
    return kept


def load() -> list:
    p = C.DATA / "universe.csv"
    if not p.exists():
        return []
    with open(p) as f:
        return list(csv.DictReader(f))


def age_days() -> float:
    p = C.DATA / "universe.csv"
    if not p.exists():
        return 1e9
    return (dt.datetime.now().timestamp() - p.stat().st_mtime) / 86400.0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    build(a.dry_run)
    sys.exit(0)
