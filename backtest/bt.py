"""Shared backtest plumbing for run_v0.py and run_grid.py: cached data, the 09:25 gap list,
warm-up drops, the sealed-window guard, and the report statistics.

No trading logic lives here. The six filters, stops and exits are gap_and_go.py's (imported, not
forked); the 09:25 premarket screen is scanner_a.finish. Windows (RULES.md §3, A1):
build 2026-04-09..2026-08-31, sealed 2026-09-01..last full trading day.
"""
from __future__ import annotations

import datetime as dt
import json
import math
import statistics
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import config as C                           # noqa: E402
import scanner_a                             # noqa: E402
import gap_and_go                                   # noqa: E402
from market_calendar import ET, at, session_close, trading_days_between  # noqa: E402

DATA = HERE / "data"
OUT = HERE / "out"
SEALED_LOG = OUT / "sealed_open.log"          # always the official path, whatever OUT is set to
DEV = False                                  # --universe dev: build window only, out/dev/, never sealed
DEV_HEADER = "DEV SUBSET, exploratory"

BUILD = (dt.date(2026, 4, 9), dt.date(2026, 8, 31))
SEALED_START = dt.date(2026, 9, 1)
LIST_AT = C.LIST_FINAL_AT                    # scanner A's final 09:25 list is what scanner B checks
WARMUP_DAILY = C.D2_SMA_DAYS                 # RULES.md §2: no 200-day SMA -> drop
WARMUP_SESSIONS = C.I3_RVOL_LOOKBACK         # RULES.md §2: fewer than 14 prior sessions -> drop
RES_SESSIONS = 60                            # A1: 60-session resistance (about three months)
ALT_SMA = 50                                 # A1: 50-day SMA trend variant


def sealed_end() -> dt.date:
    g = pd.read_csv(DATA / "gapdays.csv")
    return dt.date.fromisoformat(max(g["date"]))


def fname(sym: str) -> str:
    return sym.replace("/", "_")


# ----------------------------------------------------------------- sealed-window guard

def sealed_opened(kind: str) -> bool:
    if not SEALED_LOG.exists():
        return False
    return any(line.split("\t")[1:2] == [kind] for line in SEALED_LOG.read_text().splitlines())


def open_sealed(kind: str, note: str):
    """RULES.md §3: the sealed window is opened exactly once per run kind ("V0", "GRID_FINALISTS").
    Refuses a second open; appends a timestamped line before any sealed number is computed."""
    if DEV:
        raise SystemExit("dev subset runs never open the sealed window")
    SEALED_LOG.parent.mkdir(parents=True, exist_ok=True)
    if sealed_opened(kind):
        raise SystemExit(f"sealed window already opened for {kind} (see {SEALED_LOG}); refusing a second open")
    with open(SEALED_LOG, "a") as f:
        f.write(f"{dt.datetime.now(ET).isoformat()}\t{kind}\t{note}\n")


def sealed_read(tool: str, cells: list):
    """Log a read-only re-read of sealed data after the logged open. Refuses cells that
    were never scored on the sealed window (G001 needs the V0 open, others the GRID_FINALISTS one)."""
    if DEV:
        raise SystemExit("dev subset runs never read the sealed window")
    lines = SEALED_LOG.read_text().splitlines() if SEALED_LOG.exists() else []
    fin = [l.split("finalists ")[-1].split(" ")[0].split(",") for l in lines if "\tGRID_FINALISTS\t" in l]
    scored = ({"G001"} if sealed_opened("V0") else set()) | {x for f in fin for x in f}
    bad = [c for c in cells if c not in scored]
    if bad:
        raise SystemExit(f"sealed read refused for cells never scored on the sealed window: {bad}")
    with open(SEALED_LOG, "a") as f:
        f.write(f"{dt.datetime.now(ET).isoformat()}\tREAD\t{tool}\t{','.join(cells)}\t"
                f"read-only re-read after the logged open\n")


# ----------------------------------------------------------------- data

_daily_cache: dict = {}
_m5_cache: dict = {}


def daily(sym: str) -> pd.DataFrame:
    if sym not in _daily_cache:
        p = DATA / "daily" / f"{fname(sym)}.csv"
        _daily_cache[sym] = (pd.read_csv(p, index_col=0, parse_dates=True) if p.exists()
                             else pd.DataFrame(columns=["open", "high", "low", "close", "volume"]))
    return _daily_cache[sym]


def m5(sym: str) -> pd.DataFrame:
    """Cached 5-min extended-hours bars. The frame's first calendar date is dropped: Schwab's
    ~40,000-candle cap can cut it mid-session, and a partial day would bias the I3 baseline."""
    if sym not in _m5_cache:
        p = DATA / "m5" / f"{fname(sym)}.pkl.gz"
        if not p.exists():
            _m5_cache[sym] = None
        else:
            b = pd.read_pickle(p, compression="gzip")
            if len(b):
                first = b.index[0].date()
                b = b[b.index.date != first]
            _m5_cache[sym] = b
    return _m5_cache[sym]


def drop_m5(sym: str):
    _m5_cache.pop(sym, None)


def dev_symbols() -> list:
    import pull
    return pull.dev_symbols()


def dev_label() -> str:
    """One line naming the dev subset as the union it is, with its group sizes."""
    doc = json.loads((DATA / "dev_subset.json").read_text())
    z = doc["sizes"]
    return (f"the {z['union']}-name dev subset, the de-duplicated union of (a) the NDX-100 proxy, the top {z['a']} "
            f"NASDAQ-listed names by market cap in data/universe.csv (not the official Nasdaq-100); (b) "
            f"{z['b']} extra names from pull.DEV_EXTRA (skipped, not in the universe: "
            f"{', '.join(doc['b_skipped_not_in_universe']) or 'none'}); "
            f"(c) {z['c']} momentum mid-caps ({doc['c_rule']})")


def use_dev():
    """Switch this process to the dev subset: build window only, results under out/dev/."""
    global DEV, OUT
    DEV, OUT = True, HERE / "out" / "dev"


def gapdays(start: dt.date, end: dt.date) -> pd.DataFrame:
    g = pd.read_csv(DATA / "gapdays.csv", dtype={"symbol": str})
    g["d"] = pd.to_datetime(g["date"]).dt.date
    if DEV:
        if end > BUILD[1]:
            raise SystemExit("dev subset runs use the build window only")
        g = g[g["symbol"].isin(set(dev_symbols()))]
    return g[(g["d"] >= start) & (g["d"] <= end)].reset_index(drop=True)


def rth_sessions(bars: pd.DataFrame) -> list:
    t = bars.index.time
    m = (t >= dt.time(9, 30)) & (t < dt.time(16, 0))
    return sorted(set(bars.index[m].date))


# ----------------------------------------------------------------- candidates

@dataclass
class Cand:
    sym: str
    day: dt.date
    close: dt.time
    daily: pd.DataFrame
    bars: pd.DataFrame                       # 14 prior sessions + the day + the next session
    prior_close: float
    pm_last: float
    pm_gap: float
    pm_volume: int
    pmh: float
    next_day: Optional[dt.date]
    extra: dict = field(default_factory=dict)

    @property
    def key(self):
        return f"{self.day.isoformat()}|{self.sym}"


def build_candidates(start: dt.date, end: dt.date, log_rows: list, min_list_gap: float = C.GAP_MIN_PCT):
    """Gap days in [start, end] that make scanner A's 09:25 list and have their warm-up.
    Every ticker-day lands in log_rows with its outcome (RULES.md §8)."""
    g = gapdays(start, end)
    out = []
    for sym, grp in g.groupby("symbol", sort=True):
        b_all = m5(sym)
        d = daily(sym)
        sess = rth_sessions(b_all) if b_all is not None and len(b_all) else []
        for _, row in grp.iterrows():
            day = row["d"]
            rec = {"date": day.isoformat(), "symbol": sym, "daily_open_gap": row["gap_pct"]}
            log_rows.append(rec)
            if b_all is None or not len(b_all):
                rec["outcome"] = "drop: no 5-min bars from Schwab"
                continue
            if day not in sess:
                rec["outcome"] = "drop: no regular-hours 5-min bars on the gap day"
                continue
            i = sess.index(day)
            prior = sess[max(0, i - WARMUP_SESSIONS):i]
            # an overnight hold never reaches past the window: the last day's hold closes at 15:51
            nxt = sess[i + 1] if i + 1 < len(sess) and sess[i + 1] <= end else None
            pdly = gap_and_go.prior_daily(d, day)
            if len(pdly) < WARMUP_DAILY:
                rec["outcome"] = f"drop: warm-up, {len(pdly)} prior daily sessions (< {WARMUP_DAILY})"
                continue
            if len(prior) < WARMUP_SESSIONS:
                rec["outcome"] = f"drop: warm-up, {len(prior)} prior 5-min sessions (< {WARMUP_SESSIONS})"
                continue
            lo = pd.Timestamp(dt.datetime.combine(prior[0], dt.time(0, 0)), tz=ET)
            hi = pd.Timestamp(dt.datetime.combine(nxt or day, dt.time(23, 59)), tz=ET)
            bars = b_all[(b_all.index >= lo) & (b_all.index <= hi)]
            pc = float(pdly["close"].iloc[-1])
            upto = at(day, LIST_AT)
            last = gap_and_go.premarket_last(bars, day, upto)
            if last is None:
                rec["outcome"] = "not listed: no premarket bars by 09:25"
                continue
            gap = gap_and_go.gap_pct(last, pc)
            rec["pm_gap"] = round(gap, 3)
            if last < C.MIN_PRICE:
                rec["outcome"] = f"not listed: premarket last {last:.2f} < ${C.MIN_PRICE:g}"
                continue
            if gap < min_list_gap:
                rec["outcome"] = f"not listed: premarket gap {gap:+.2f}% < {min_list_gap:g}%"
                continue
            c0 = {"symbol": sym, "schwab_symbol": sym, "price": last, "prev_close": pc, "gap_pct": round(gap, 2),
                  "market_cap": 0}
            fin = scanner_a.finish([c0], {sym: bars}, day, upto)
            if not fin:
                rec["outcome"] = (f"not listed: premarket volume {gap_and_go.premarket_volume(bars, day, upto):,.0f} "
                                  f"< {C.PM_MIN_VOLUME:,}")
                continue
            f0 = fin[0]
            rec["outcome"] = "candidate"
            out.append(Cand(sym, day, session_close(day), d, bars, pc, last, gap, f0["pm_volume"], f0["pm_high"], nxt))
    out.sort(key=lambda c: (c.day, c.sym))
    return out


def bucket(outcome: str) -> str:
    """Outcome text without its numbers, for the funnel counts."""
    import re
    return re.split(r"[-+]?\$?\d", outcome, maxsplit=1)[0].rstrip(" ,(:") if outcome else "?"


def marks(day: dt.date, close: dt.time) -> list:
    """Scanner B's decision times: every 5-min mark whose last closed bar ends in the entry window."""
    earliest, latest = gap_and_go.entry_window(day, close)
    t, end, out = at(day, earliest), at(day, latest), []
    while t <= end:
        out.append(t)
        t += gap_and_go.BAR
    return out


def day_rth(c: Cand) -> pd.DataFrame:
    return gap_and_go.rth_bars(c.bars, c.day, c.close)


def next_open(c: Cand) -> Optional[float]:
    """The next session's 09:30 open (A1 overnight exit); None when that session is not in the data."""
    if c.next_day is None:
        return None
    r = gap_and_go.rth_bars(c.bars, c.next_day, session_close(c.next_day))
    return float(r["open"].iloc[0]) if len(r) else None


# ----------------------------------------------------------------- statistics

def mean(x):
    return sum(x) / len(x) if x else float("nan")


def sd(x):
    return statistics.stdev(x) if len(x) > 1 else float("nan")


def ci95(x):
    """Normal-approximation 95% range for the mean (mean +- 1.96 SE)."""
    if len(x) < 2:
        return (float("nan"), float("nan"))
    se = sd(x) / math.sqrt(len(x))
    return (mean(x) - 1.96 * se, mean(x) + 1.96 * se)


def mde(x, n: int = 30):
    """Smallest true average R that n trades detect at 5% two-sided with 80% power, using x's spread."""
    return (1.959964 + 0.841621) * sd(x) / math.sqrt(n) if len(x) > 1 else float("nan")


def max_drawdown(rs):
    peak = cum = dd = 0.0
    for r in rs:
        cum += r
        peak = max(peak, cum)
        dd = max(dd, peak - cum)
    return dd


def longest_under_water(daily_r):
    """Longest run of sessions with cumulative R below its prior peak."""
    peak = cum = 0.0
    run = best = 0
    for r in daily_r:
        cum += r
        if cum >= peak - 1e-12:
            peak, run = max(peak, cum), 0
        else:
            run += 1
            best = max(best, run)
    return best


def sessions(start: dt.date, end: dt.date) -> list:
    return trading_days_between(start, end)


def daily_r(trades: list, days: list) -> list:
    """Net R summed by exit session over every session in `days`, flat days = 0."""
    by = {d: 0.0 for d in days}
    for t in trades:
        if t["exit_date"] in by:
            by[t["exit_date"]] += t["r_net"]
    return [by[d] for d in days]


def sharpe(rets):
    """Annualised Sharpe of daily returns, sqrt(252), risk-free 0."""
    if len(rets) < 2:
        return float("nan")
    s = sd(rets)
    return mean(rets) / s * math.sqrt(252) if s > 0 else float("nan")


def daily_sharpe(trades, days, risk=C.RISK_PER_TRADE_PCT / 100.0):
    """1% risk per trade, daily P&L incl. flat days, sqrt(252), rf 0."""
    return sharpe([r * risk for r in daily_r(trades, days)])


def bh_sharpe(syms: list, days: list) -> float:
    """Buy-and-hold Sharpe of an equal-weight basket of syms (close to close), over `days`."""
    if not days:
        return float("nan")
    rets = []
    cols = []
    for s in syms:
        d = daily(s)
        if d.empty:
            continue
        c = d["close"]
        c = c[(c.index >= pd.Timestamp(days[0]) - pd.Timedelta(days=10)) & (c.index <= pd.Timestamp(days[-1]))]
        cols.append(c.pct_change().rename(s))
    if not cols:
        return float("nan")
    df = pd.concat(cols, axis=1)
    df = df[(df.index >= pd.Timestamp(days[0])) & (df.index <= pd.Timestamp(days[-1]))]
    rets = df.mean(axis=1, skipna=True).dropna().tolist()
    return sharpe(rets)


def percentile_of(x: float, dist: list) -> float:
    """Percent of the distribution below x (ties count half)."""
    if not dist:
        return float("nan")
    below = sum(1 for d in dist if d < x)
    eq = sum(1 for d in dist if d == x)
    return 100.0 * (below + 0.5 * eq) / len(dist)


def write_json(path: Path, obj):
    if DEV and isinstance(obj, dict):
        obj = {"_header": DEV_HEADER, **obj}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, indent=1, default=str))
    tmp.replace(path)


def write_csv(path: Path, rows: list, fields: list = None):
    path.parent.mkdir(parents=True, exist_ok=True)
    df = pd.DataFrame(rows, columns=fields) if fields else pd.DataFrame(rows)
    if DEV:
        df.insert(0, "_header", DEV_HEADER)
    tmp = path.with_suffix(path.suffix + ".tmp")
    df.to_csv(tmp, index=False)
    tmp.replace(path)
