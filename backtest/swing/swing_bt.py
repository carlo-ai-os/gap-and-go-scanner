"""Swing gap-up backtest on daily bars (RULES_SWING.md, including amendment A1).

Signal (§3), clean-data screen (A1.1), entry/stop/exits X1-X3 (§4) with holds in NYSE sessions
(A1.2), costs (§5), random control (§9), stats (§7), pass rules (§10 as amended by A1.4: net %
per trade binding, R secondary). Statistics helpers are backtest/bt.py's (mean, sd, ci95,
max_drawdown, longest_under_water, daily_r, sharpe, percentile_of); no trading logic is shared
with gap_and_go.py.

Build window only by default: every frame is cut at BUILD_END before anything is scored.
--final opens the sealed window once (logged in out/sealed_open.log before any sealed bar is read).

Run from the project folder:  python3 backtest/swing/swing_bt.py [--final]
"""
from __future__ import annotations

import argparse
import bisect
import datetime as dt
import json
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))           # backtest/ (bt.py)
sys.path.insert(0, str(HERE.parents[1]))       # project folder

import bt                                      # noqa: E402
from market_calendar import ET                 # noqa: E402

DATA = HERE / "data" / "daily"
MANIFEST = HERE / "data" / "pull_manifest.json"
OUT = HERE / "out"
SEALED_LOG = OUT / "sealed_open.log"
RESULTS = HERE / "RESULTS_SWING.md"
UNIVERSE = HERE.parents[1] / "data" / "universe.csv"         # the same file pull_daily.py used

BUILD_END = dt.date(2018, 12, 31)
SEALED_START = dt.date(2019, 1, 1)
SEALED_END = dt.date(2026, 10, 27)
SPY_FIRST = dt.date(1993, 1, 29)             # A1.2: SPY's dates are the calendar from here on

GAP_MIN = 1.08              # §3.1 open >= 1.08 x prior close
SMA_DAYS = 200              # §3.3 / §3.5
MIN_PRICE = 3.0             # §3.4
STOP_FRAC = 0.99            # §4 stop = day-0 low - 1%
EMA_DAYS = 8                # §4 X1
EXITS = {"X1": 60, "X2": 20, "X3": 5}   # max hold (X1) / time exit session (X2, X3)
COST = 0.0010               # §5 per side
STRESS = 0.0020             # §5 stress row
BAD_TOL = 0.005             # §2 open/close outside [low, high] by more than 0.5% -> bad bar
N_DRAWS = 500               # §9
SEED = 20261028             # §9
PLAY_USD = 5_000            # §7 / §10.4 EXAMPLE position size; set your own
DD_CAP_USD = 10_000         # §10.4 EXAMPLE cap: 10% of a $100,000 account; set your own
PCTL_PASS = 100 - 10 / 3    # §10.3 3-way Bonferroni on the 90th percentile
MIN_TRADES = 30             # §10.1
RISK = 0.01                 # §7 R basis: 1% risk per trade

# A1.1 clean-data screen
ADV_MIN_USD = 5_000_000     # A1.1.1 mean close x volume over the 20 prior bars
SCREEN_BARS = 20            # A1.1.1 / .3 / .6 lookback
FLAT_MAX = 0                # A1.1.3 "fewer than 5% of 20" = 0 zero-range bars
PRIOR_MAX_DAYS = 4          # A1.1.4
HOLE_MAX_DAYS = 10          # A1.1.5 within the 200 prior bars
SCREENS = ("adv", "range", "flat20", "prior_fresh", "holes200", "dropped20", "adj_suspect")


# ----------------------------------------------------------------- data

def fname(sym: str) -> str:
    return sym.replace("/", "_")


def clean(df: pd.DataFrame):
    """§2 bad bars: any price <= 0, high < low, or open/close outside [low, high] by > 0.5%;
    A1.3: Saturday/Sunday bars. Returns (clean frame, bad-bar count, non-positive-bar count,
    dates of the dropped bars). Non-positive prices are the mark of Schwab's subtractive
    back-adjustment (special dividends, spin-offs)."""
    o, h, l, c = (df[k] for k in ("open", "high", "low", "close"))
    nonpos = (df[["open", "high", "low", "close"]] <= 0).any(axis=1)
    bad = (nonpos | (h < l)
           | (o > h * (1 + BAD_TOL)) | (o < l * (1 - BAD_TOL))
           | (c > h * (1 + BAD_TOL)) | (c < l * (1 - BAD_TOL))
           | df[["open", "high", "low", "close"]].isna().any(axis=1)
           | pd.Series(df.index.dayofweek >= 5, index=df.index))
    return df[~bad], int(bad.sum()), int(nonpos.sum()), np.array([d.date() for d in df.index[bad]])


def load(sym: str, end: dt.date):
    """Cleaned bars up to and including `end`; nothing after `end` is ever returned."""
    p = DATA / f"{fname(sym)}.csv"
    if not p.exists():
        return None, 0, 0, np.array([])
    df = pd.read_csv(p, index_col=0, parse_dates=True)
    df = df[df.index <= pd.Timestamp(end)].sort_index()
    df = df[~df.index.duplicated(keep="last")]
    return clean(df)


# ----------------------------------------------------------------- indicators

def ema(close: np.ndarray, n: int = EMA_DAYS) -> np.ndarray:
    """§4: seeded with the mean of the first n closes (at index n-1), then alpha = 2/(n+1).
    Value at i uses closes <= i only."""
    e = np.full(len(close), np.nan)
    if len(close) < n:
        return e
    a = 2.0 / (n + 1)
    e[n - 1] = close[:n].mean()
    for i in range(n, len(close)):
        e[i] = a * close[i] + (1 - a) * e[i - 1]
    return e


def prior_mean(x: np.ndarray, n: int) -> np.ndarray:
    """Mean of x over the n values BEFORE i (x[i] excluded); NaN for i < n."""
    out = np.full(len(x), np.nan)
    if len(x) <= n:
        return out
    cs = np.concatenate([[0.0], np.cumsum(x)])
    i = np.arange(n, len(x))
    out[n:] = (cs[i] - cs[i - n]) / n
    return out


def sma_prior(close: np.ndarray, n: int = SMA_DAYS) -> np.ndarray:
    """SMA of the n closes BEFORE i (close[i] excluded); NaN for i < n."""
    return prior_mean(close, n)


def adr20(h: np.ndarray, l: np.ndarray) -> np.ndarray:
    """Mean of (high/low - 1) x 100 over the 20 bars before i."""
    return prior_mean(h / l - 1, 20) * 100


def signals(o, h, l, c) -> np.ndarray:
    """§3 boolean mask: all five rules, known at day 0's open."""
    n = len(o)
    m = np.zeros(n, dtype=bool)
    if n <= SMA_DAYS:
        return m
    sma = sma_prior(c)
    i = np.arange(SMA_DAYS, n)
    m[i] = ((o[i] >= GAP_MIN * c[i - 1]) & (o[i] > h[i - 1]) & (o[i] > sma[i]) & (o[i] > MIN_PRICE))
    return m


def eligible(o) -> np.ndarray:
    """§9 control pool rules 4-5: open > $3 and >= 200 prior bars."""
    m = np.zeros(len(o), dtype=bool)
    m[SMA_DAYS:] = o[SMA_DAYS:] > MIN_PRICE
    return m


def screen_parts(dates, h, l, c, v, dropped_dates, nonpos: int) -> dict:
    """A1.1: one boolean mask per screen item, True = passes. Uses bars before day 0 plus day 0's
    and the prior bar's range (known by day 0's open: the prior bar; day 0's range is the
    no-trade-quote check, A1.1.2)."""
    n = len(c)
    i = np.arange(n)
    dollar = c * np.nan_to_num(v, nan=0.0)
    adv = prior_mean(dollar, SCREEN_BARS)
    flat = (h <= l).astype(float)
    flat20 = prior_mean(flat, SCREEN_BARS) * SCREEN_BARS
    rng = h > l
    prior_rng = np.concatenate([[False], rng[:-1]])
    days = np.array([(dates[k] - dates[k - 1]).days if k else 9999 for k in range(n)])
    # largest gap between consecutive bars among the 200 bars before i: gaps days[j], j = i-199..i-1
    hole = pd.Series(days, dtype=float).rolling(SMA_DAYS - 1).max().shift(1).to_numpy()
    if len(dropped_dates):
        dd = np.array(sorted(dropped_dates), dtype="datetime64[D]")
        d64 = np.array(dates, dtype="datetime64[D]")
        lo_i = np.maximum(i - SCREEN_BARS, 0)
        a = np.searchsorted(dd, d64[lo_i], "left")
        b = np.searchsorted(dd, d64, "right")
        dropped_ok = (b - a) == 0
    else:
        dropped_ok = np.ones(n, dtype=bool)
    with np.errstate(invalid="ignore"):
        parts = {"adv": adv >= ADV_MIN_USD, "range": rng & prior_rng, "flat20": flat20 <= FLAT_MAX + 1e-9,
                 "prior_fresh": days <= PRIOR_MAX_DAYS, "holes200": hole <= HOLE_MAX_DAYS,
                 "dropped20": dropped_ok, "adj_suspect": np.full(n, nonpos == 0)}
    return {k: np.nan_to_num(v_, nan=0).astype(bool) for k, v_ in parts.items()}


# ----------------------------------------------------------------- NYSE sessions (A1.2)

def nyse_sessions(data: dict, spy, start: dt.date, end: dt.date) -> list:
    """A1.2: SPY's own dates from 1993-01-29; before that, the weekdays on which at least half as
    many names have a bar as on that month's busiest date."""
    cnt = {}
    for d in data.values():
        for x in d.dates[d.dates < SPY_FIRST]:
            cnt[x] = cnt.get(x, 0) + 1
    peak = {}
    for x, k in cnt.items():
        peak[(x.year, x.month)] = max(peak.get((x.year, x.month), 0), k)
    early = [x for x, k in cnt.items() if x.weekday() < 5 and k * 2 >= peak[(x.year, x.month)]]
    late = [x for x in (spy.dates if spy is not None else []) if x >= SPY_FIRST]
    return sorted(x for x in set(early) | set(late) if start <= x <= end)


def target_bars(dates, E, K: int, sess64: np.ndarray) -> np.ndarray:
    """A1.2: bar offset (from each entry) of the symbol's first bar on or after the K-th NYSE
    session after day 0; -1 when that session or bar is past the frame (window/data end)."""
    d64 = np.array(dates, dtype="datetime64[D]")
    E = np.asarray(E, dtype=int)
    s = np.searchsorted(sess64, d64[E], "right") + K - 1
    out = np.full(len(E), -1)
    ok = s < len(sess64)
    j = np.searchsorted(d64, sess64[np.minimum(s, len(sess64) - 1)], "left")
    ok &= j < len(d64)
    out[ok] = j[ok] - E[ok]
    return out


# ----------------------------------------------------------------- simulation

def simulate(o, h, l, c, e, E, exit_id: str, cost: float = COST, kb=None):
    """Vectorised §4 exits for entry indices E on one symbol's bars (already cut at the window
    end). kb: per-entry bar offset of the time exit (A1.2, from target_bars; -1 = none in the
    frame); default = EXITS[exit_id] bars. Returns dict of arrays: exit_idx, exit_raw, exit_fill,
    reason (0 stop, 1 time, 2 ema, 3 end), entry_fill, stop, r_net, r_gross, pct_net."""
    E = np.asarray(E, dtype=int)
    n = len(o)
    if kb is None:
        kb = np.full(len(E), EXITS[exit_id])
    kb = np.asarray(kb, dtype=int)
    horizon = np.where(kb > 0, kb, n - 1 - E)
    K = int(horizon.max()) if len(E) else 0
    entry_raw = o[E]
    entry_fill = entry_raw * (1 + cost)
    stop = STOP_FRAC * l[E]
    exit_idx = np.full(len(E), -1)
    exit_raw = np.full(len(E), np.nan)
    reason = np.full(len(E), -1)
    open_ = np.ones(len(E), dtype=bool)
    pending = (c[E] < e[E]) if exit_id == "X1" else np.zeros(len(E), dtype=bool)
    for k in range(1, K + 1):
        idx = E + k
        avail = idx <= n - 1
        # bars run out: sell at the last close in the frame
        end = open_ & ~avail
        exit_idx[end], exit_raw[end], reason[end] = n - 1, c[n - 1], 3
        open_ &= avail
        if not open_.any():
            break
        j = np.where(open_, idx, 0)
        oo, ll, cc = o[j], l[j], c[j]
        gap_stop = open_ & (oo <= stop)
        ema_out = open_ & pending
        at_open = gap_stop | ema_out
        exit_idx[at_open], exit_raw[at_open] = j[at_open], oo[at_open]
        reason[at_open] = np.where(gap_stop[at_open], 0, 2)
        open_ &= ~at_open
        hit = open_ & (ll <= stop)
        exit_idx[hit], exit_raw[hit], reason[hit] = j[hit], stop[hit], 0
        open_ &= ~hit
        timed = open_ & (kb == k)
        exit_idx[timed], exit_raw[timed], reason[timed] = j[timed], cc[timed], 1
        open_ &= ~timed
        if exit_id == "X1":
            pending = open_ & (cc < e[j])
    # safety net: any trade still unassigned is sold at the frame's last close
    rest = exit_idx < 0
    exit_idx[rest], exit_raw[rest], reason[rest] = n - 1, c[n - 1], 3
    exit_fill = exit_raw * (1 - cost)
    risk = entry_fill - stop
    return {"exit_idx": exit_idx, "exit_raw": exit_raw, "exit_fill": exit_fill, "reason": reason,
            "entry_fill": entry_fill, "stop": stop,
            "r_net": (exit_fill - entry_fill) / risk,
            "r_gross": (exit_raw - entry_raw) / (entry_raw - stop),
            "pct_net": exit_fill / entry_fill - 1}


REASONS = {0: "stop", 1: "time", 2: "ema", 3: "end"}


# ----------------------------------------------------------------- one window

class Sym:
    __slots__ = ("sym", "dates", "o", "h", "l", "c", "v", "e", "sig_raw", "parts", "screen", "sig",
                 "elig", "adr", "dropped", "nonpos")

    def __init__(self, sym, df, dropped, nonpos=0, dropped_dates=()):
        self.sym = sym
        self.dates = np.array([d.date() for d in df.index])
        self.o, self.h, self.l, self.c = (df[k].to_numpy(float) for k in ("open", "high", "low", "close"))
        self.v = df["volume"].to_numpy(float) if "volume" in df else np.full(len(df), np.nan)
        self.e = ema(self.c)
        self.sig_raw = signals(self.o, self.h, self.l, self.c)
        self.parts = screen_parts(self.dates, self.h, self.l, self.c, self.v, np.asarray(dropped_dates), nonpos)
        self.screen = np.logical_and.reduce([self.parts[k] for k in SCREENS])
        self.sig = self.sig_raw & self.screen
        self.elig = eligible(self.o) & self.screen & ~self.sig_raw
        self.adr = adr20(self.h, self.l)
        self.dropped = dropped
        self.nonpos = nonpos


def universe() -> list:
    return list(pd.read_csv(UNIVERSE)["schwab_symbol"])


def load_all(end: dt.date, syms: list):
    out, dropped = {}, 0
    for s in syms:
        df, d, npos, ddates = load(s, end)
        dropped += d
        if df is None or df.empty:
            continue
        out[s] = Sym(s, df, d, npos, ddates)
    return out, dropped


def snap(sessions: list, d: dt.date) -> dt.date:
    """The first session on or after d (the last session if none): bars on off-calendar dates
    book their P&L there."""
    k = bisect.bisect_left(sessions, d)
    return sessions[min(k, len(sessions) - 1)]


def run_window(data: dict, start: dt.date, end: dt.date, cost: float, ctrl: bool, sessions: list):
    """Trades for every exit in [start, end] (frames already cut at end), plus the control."""
    rng = np.random.default_rng(SEED)
    sess64 = np.array(sessions, dtype="datetime64[D]")
    res = {x: [] for x in EXITS}
    pools = []                 # one entry per real trade, same order for every exit
    for s in sorted(data):
        d = data[s]
        in_win = (d.dates >= start) & (d.dates <= end)
        E = np.where(d.sig & in_win)[0]
        if not len(E):
            continue
        last_is_window_end = d.dates[-1] >= sessions[-1]
        for x in EXITS:
            kb = target_bars(d.dates, E, EXITS[x], sess64)
            r = simulate(d.o, d.h, d.l, d.c, d.e, E, x, cost, kb)
            for t in range(len(E)):
                i, xi = E[t], r["exit_idx"][t]
                reason = REASONS[int(r["reason"][t])]
                if reason == "end":
                    reason = "window_end" if last_is_window_end else "data_end"
                n_sess = (bisect.bisect_right(sessions, d.dates[xi]) - bisect.bisect_right(sessions, d.dates[i]))
                res[x].append({
                    "sym": s, "entry_date": d.dates[i], "exit_date": d.dates[xi], "year": d.dates[i].year,
                    "entry_s": snap(sessions, d.dates[i]), "exit_s": snap(sessions, d.dates[xi]),
                    "entry_i": int(i), "exit_i": int(xi), "held": int(xi - i), "held_sessions": int(n_sess),
                    "missing_bars": int(max(0, n_sess - (xi - i))),
                    "entry_fill": float(r["entry_fill"][t]), "stop": float(r["stop"][t]),
                    "exit_fill": float(r["exit_fill"][t]), "reason": reason,
                    "r_net": float(r["r_net"][t]), "r_gross": float(r["r_gross"][t]),
                    "pct_net": float(r["pct_net"][t]),
                    "gap_pct": float((d.o[i] / d.c[i - 1] - 1) * 100), "adr20": float(d.adr[i])})
        if ctrl:
            yrs = np.array([dd.year for dd in d.dates])
            for i in E:
                y = d.dates[i].year
                pool = np.where(d.elig & in_win & (yrs == y))[0]
                pools.append((s, pool))
    ctrl_out = None
    if ctrl:
        n = len(pools)
        draws = np.zeros((N_DRAWS, n), dtype=int)       # index into each trade's pool
        sizes = np.array([len(p) for _, p in pools])
        for j in range(n):
            if sizes[j]:
                draws[:, j] = rng.integers(0, sizes[j], size=N_DRAWS)
        ctrl_out = {}
        for x in EXITS:
            mat = np.full((N_DRAWS, n), np.nan)
            matp = np.full((N_DRAWS, n), np.nan)
            cache = {}
            for j, (s, pool) in enumerate(pools):
                if not len(pool):
                    continue
                key = (s, pool[0], len(pool))
                if key not in cache:
                    d = data[s]
                    kb = target_bars(d.dates, pool, EXITS[x], sess64)
                    r = simulate(d.o, d.h, d.l, d.c, d.e, pool, x, cost, kb)
                    cache[key] = (r["r_net"], r["pct_net"])
                mat[:, j] = cache[key][0][draws[:, j]]
                matp[:, j] = cache[key][1][draws[:, j]]
            ctrl_out[x] = {"means": np.nanmean(mat, axis=1).tolist(),
                           "means_pct": np.nanmean(matp, axis=1).tolist(),
                           "empty_pools": int((sizes == 0).sum()),
                           "pool_mean_r": float(np.nanmean(mat)), "pool_mean_pct": float(np.nanmean(matp))}
    return res, ctrl_out


# ----------------------------------------------------------------- stats

def ordered(trades):
    return sorted(trades, key=lambda t: (t["exit_date"], t["entry_date"], t["sym"]))


def mtm_daily(trades, data, sessions):
    """Equal-dollar, marked to market (§7): each trade's daily P&L as a fraction of its notional;
    sums telescope to pct_net. Summed across trades per session (off-calendar bars snap forward)."""
    pos = {d: k for k, d in enumerate(sessions)}

    def p(x):
        return pos[x] if x in pos else pos[snap(sessions, x)]
    pnl = np.zeros(len(sessions))
    for t in trades:
        d = data[t["sym"]]
        i, xi, ef = t["entry_i"], t["exit_i"], t["entry_fill"]
        if xi == i:
            pnl[p(d.dates[i])] += t["exit_fill"] / ef - 1
            continue
        pnl[p(d.dates[i])] += d.c[i] / ef - 1
        for k in range(i + 1, xi):
            pnl[p(d.dates[k])] += (d.c[k] - d.c[k - 1]) / ef
        pnl[p(d.dates[xi])] += (t["exit_fill"] - d.c[xi - 1]) / ef
    return pnl


def open_counts(trades, sessions):
    pos = {d: k for k, d in enumerate(sessions)}
    delta = np.zeros(len(sessions) + 1)
    for t in trades:
        delta[pos[t.get("entry_s", t["entry_date"])]] += 1
        delta[pos[t.get("exit_s", t["exit_date"])] + 1] -= 1
    return np.cumsum(delta)[:-1]


def pf(rs):
    g = sum(r for r in rs if r > 0)
    lo = -sum(r for r in rs if r < 0)
    return g / lo if lo > 0 else float("inf")


def summarize(trades, data, sessions, ctrl_means=None, ctrl_means_pct=None):
    tr = ordered(trades)
    rs = [t["r_net"] for t in tr]
    ps = [100 * t["pct_net"] for t in tr]
    years = len(sessions) / 252
    dr = bt.daily_r([dict(t, exit_date=t.get("exit_s", t["exit_date"])) for t in tr], sessions)
    sh_r = bt.sharpe([r * RISK for r in dr])
    mtm = mtm_daily(tr, data, sessions)
    sh_m = bt.sharpe(mtm.tolist())
    usd = [t["pct_net"] * PLAY_USD for t in tr]
    oc = open_counts(tr, sessions)
    lo, hi = bt.ci95(rs)
    plo, phi = bt.ci95(ps)
    by_tk, by_tk_p = {}, {}
    for t in tr:
        by_tk[t["sym"]] = by_tk.get(t["sym"], 0.0) + t["r_net"]
        by_tk_p[t["sym"]] = by_tk_p.get(t["sym"], 0.0) + t["pct_net"]
    best = max(by_tk, key=by_tk.get) if by_tk else None
    best_p = max(by_tk_p, key=by_tk_p.get) if by_tk_p else None
    wo = [t["r_net"] for t in tr if t["sym"] != best]
    wo_p = [100 * t["pct_net"] for t in tr if t["sym"] != best_p]
    per_year = {}
    for t in tr:
        per_year.setdefault(t["year"], []).append(t)
    yrows = {y: {"trades": len(v), "avg_r": bt.mean([t["r_net"] for t in v]),
                 "sum_r": sum(t["r_net"] for t in v),
                 "win": 100 * sum(t["pct_net"] > 0 for t in v) / len(v),
                 "avg_pct": 100 * bt.mean([t["pct_net"] for t in v]),
                 "sum_pct": 100 * sum(t["pct_net"] for t in v)} for y, v in sorted(per_year.items())}
    reasons = {}
    for t in tr:
        reasons[t["reason"]] = reasons.get(t["reason"], 0) + 1
    nan = float("nan")
    out = {
        "trades": len(tr),
        # binding (A1.4): net % per trade, equal dollars
        "avg_pct": bt.mean(ps) if ps else nan, "ci95_pct": [plo, phi],
        "median_pct": float(np.median(ps)) if ps else nan,
        "win": 100 * sum(p > 0 for p in ps) / len(ps) if ps else nan,
        "pf_pct": pf(ps),
        "best_ticker_pct": best_p, "best_ticker_sum_pct": 100 * by_tk_p[best_p] if best_p else nan,
        "avg_pct_wo_best": bt.mean(wo_p) if wo_p else nan, "trades_wo_best_pct": len(wo_p),
        "years_positive_pct": sum(1 for v in yrows.values() if v["sum_pct"] > 0),
        # secondary: R
        "avg_r": bt.mean(rs) if rs else nan,
        "avg_r_gross": bt.mean([t["r_gross"] for t in tr]) if tr else nan,
        "ci95": [lo, hi], "pf": pf(rs), "sum_r": sum(rs),
        "median_r": float(np.median(rs)) if rs else nan,
        "best_ticker": best, "best_ticker_sum_r": by_tk.get(best),
        "avg_r_wo_best": bt.mean(wo) if wo else nan, "trades_wo_best": len(wo),
        "years_positive": sum(1 for v in yrows.values() if v["sum_r"] > 0),
        "years_traded": len(yrows),
        "avg_held": bt.mean([t["held"] for t in tr]) if tr else nan,
        "avg_held_sessions": bt.mean([t.get("held_sessions", t["held"]) for t in tr]) if tr else nan,
        "flagged_holds": sum(1 for t in tr if t.get("missing_bars", 0) > 0),
        "max_dd_r": bt.max_drawdown(rs), "under_water_sessions": bt.longest_under_water(dr),
        "max_dd_usd": bt.max_drawdown(usd), "sum_usd": sum(usd),
        "under_water_usd_sessions": bt.longest_under_water(mtm.tolist()),
        "sharpe_r": sh_r, "t_r": sh_r * math.sqrt(years),
        "sharpe_mtm": sh_m, "t_mtm": sh_m * math.sqrt(years), "years": years,
        "open_mean": float(oc.mean()) if len(oc) else 0.0, "open_max": int(oc.max()) if len(oc) else 0,
        "capital_mean_usd": float(oc.mean()) * PLAY_USD if len(oc) else 0.0,
        "capital_max_usd": int(oc.max()) * PLAY_USD if len(oc) else 0,
        "per_year": yrows, "reasons": reasons,
    }
    if ctrl_means is not None:
        out["ctrl_pctl"] = bt.percentile_of(out["avg_r"], ctrl_means)
        out["ctrl_median"] = float(np.median(ctrl_means))
    if ctrl_means_pct is not None:
        cm = [100 * m for m in ctrl_means_pct]
        out["ctrl_pctl_pct"] = bt.percentile_of(out["avg_pct"], cm)
        out["ctrl_median_pct"] = float(np.median(cm))
        out["ctrl_p90_pct"] = float(np.percentile(cm, 90))
        out["ctrl_p967_pct"] = float(np.percentile(cm, PCTL_PASS))
    out["pass"] = pass_rules(out)
    out["pass_r_secondary"] = pass_rules_r(out)
    return out


def pass_rules(s):
    """§10 as amended by A1.4 (binding only on the sealed window): rules 2, 3, 5, 6 on net %."""
    r = {"1_trades": s["trades"] >= MIN_TRADES, "2_avg_pct": s["avg_pct"] > 0,
         "3_random_pct": s.get("ctrl_pctl_pct", float("nan")) >= PCTL_PASS,
         "4_dd_usd": s["max_dd_usd"] <= DD_CAP_USD, "5_wo_best_pct": s["avg_pct_wo_best"] > 0,
         "6_half_years_pct": s["years_positive_pct"] * 2 >= s["years_traded"]}
    r["all"] = all(r.values())
    return r


def pass_rules_r(s):
    """The original §10 rules on R: secondary, reported, never binding after A1."""
    r = {"2_avg_r": s["avg_r"] > 0, "3_random_r": s.get("ctrl_pctl", float("nan")) >= PCTL_PASS,
         "5_wo_best_r": s["avg_r_wo_best"] > 0, "6_half_years_r": s["years_positive"] * 2 >= s["years_traded"]}
    r["all"] = all(r.values())
    return r


def bh(data, sessions, syms, clip=None, screened=False):
    """Buy-and-hold close-to-close (price only) over `sessions`: Sharpe and CAGR. clip
    (diagnostic for data glitches): drop name-days whose prior close is <= $3 (near-zero
    back-adjusted prices) or whose return is above +clip or below -clip/2. screened: count a
    name-day only when that day passes the A1.1 screen (the trades' own data standard)."""
    idx = pd.Index(sessions)
    cols = []
    for s in syms:
        if s not in data:
            continue
        d = data[s]
        ser = pd.Series(d.c, index=d.dates)
        ok = pd.Series(d.screen, index=d.dates)
        w = (ser.index >= sessions[0]) & (ser.index <= sessions[-1])
        ser, ok = ser[w], ok[w]
        if len(ser) < 2:
            continue
        r = ser.pct_change()
        if screened:
            r = r.where(ok)
        if clip is not None:
            r = r.where((r <= clip) & (r >= -clip / 2) & (ser.shift(1) > MIN_PRICE))
        cols.append(r.rename(s))
    if not cols:
        return {"sharpe": float("nan"), "cagr": float("nan"), "n": 0}
    df = pd.concat(cols, axis=1).reindex(idx)
    rets = df.mean(axis=1, skipna=True).fillna(0.0)
    rets = rets.iloc[1:]
    yrs = len(rets) / 252
    growth = float((1 + rets).prod())
    return {"sharpe": bt.sharpe(rets.tolist()), "cagr": 100 * (growth ** (1 / yrs) - 1) if yrs > 0 else float("nan"),
            "n": len(cols), "start": str(sessions[0]), "end": str(sessions[-1])}


def screen_counts(data, start, end):
    """How many §3 signals in the window each A1.1 item removes (alone, and in all)."""
    out = {k: 0 for k in SCREENS}
    raw = kept = 0
    for d in data.values():
        w = d.sig_raw & (d.dates >= start) & (d.dates <= end)
        raw += int(w.sum())
        kept += int((w & d.screen).sum())
        for k in SCREENS:
            out[k] += int((w & ~d.parts[k]).sum())
    return {"raw_signals": raw, "kept": kept, "fail_each": out}


def subset(trades, f):
    v = [t for t in trades if f(t)]
    nan = float("nan")
    return {"trades": len(v), "avg_pct": 100 * bt.mean([t["pct_net"] for t in v]) if v else nan,
            "avg_r": bt.mean([t["r_net"] for t in v]) if v else nan,
            "win": 100 * sum(t["pct_net"] > 0 for t in v) / len(v) if v else nan}


def diagnostics(trades, data, sessions):
    out = {
        "adr<4": subset(trades, lambda t: t["adr20"] < 4),
        "adr4-8": subset(trades, lambda t: 4 <= t["adr20"] <= 8),
        "adr>8": subset(trades, lambda t: t["adr20"] > 8),
        "gap<=50": subset(trades, lambda t: t["gap_pct"] <= 50),
        "2010_on": subset(trades, lambda t: t["entry_date"] >= dt.date(2010, 1, 1)),
        "pre2010": subset(trades, lambda t: t["entry_date"] < dt.date(2010, 1, 1)),
        "unflagged_holds": subset(trades, lambda t: t["missing_bars"] == 0),
    }
    risk = np.array([(t["entry_fill"] - t["stop"]) / t["entry_fill"] * 100 for t in trades])
    out["risk_pct"] = {"median": float(np.median(risk)) if len(risk) else float("nan"),
                       "min": float(risk.min()) if len(risk) else float("nan"),
                       "share_below_2": float(100 * (risk < 2).mean()) if len(risk) else float("nan")}
    rs = sorted(t["r_net"] for t in trades)
    tot = sum(rs)
    tight = sum(t["r_net"] for t, r in zip(trades, risk) if r < 2)
    out["risk_pct"]["share_of_total_r_from_below_2"] = 100 * tight / tot if tot else float("nan")
    out["risk>=2"] = subset([t for t, r in zip(trades, risk) if r >= 2], lambda t: True)
    out["risk<2"] = subset([t for t, r in zip(trades, risk) if r < 2], lambda t: True)
    return out


# ----------------------------------------------------------------- sealed guard

def sealed_opened() -> bool:
    return SEALED_LOG.exists() and any(l.split("\t")[1:2] == ["SWING_SEALED"]
                                       for l in SEALED_LOG.read_text().splitlines())


def open_sealed(note: str):
    """§6: the sealed window is opened once; the line is written before any sealed bar is read."""
    OUT.mkdir(parents=True, exist_ok=True)
    if sealed_opened():
        raise SystemExit(f"sealed window already opened (see {SEALED_LOG}); refusing a second open")
    with open(SEALED_LOG, "a") as f:
        f.write(f"{dt.datetime.now(ET).isoformat()}\tSWING_SEALED\t{note}\n")


def assert_no_sealed(data: dict, end: dt.date):
    for d in data.values():
        if len(d.dates) and d.dates[-1] > end:
            raise SystemExit(f"{d.sym}: bar after {end} reached scoring; refusing")


# ----------------------------------------------------------------- driver

def depth_report(data_build):
    m = json.loads(MANIFEST.read_text()) if MANIFEST.exists() else {}
    uni = universe()
    st = {"universe": len(uni), "manifest": len(m)}
    st["ok"] = sum(1 for s in uni if m.get(s, {}).get("status") == "ok")
    st["empty"] = [s for s in uni if m.get(s, {}).get("status") == "empty"]
    st["error"] = {s: m[s].get("error") for s in uni if m.get(s, {}).get("status") == "error"}
    st["missing"] = [s for s in uni if s not in m]
    firsts = sorted(m[s]["first"] for s in uni if m.get(s, {}).get("first"))
    st["earliest_first"] = firsts[0] if firsts else None
    st["first_bar_by_era"] = {
        "1985-01-02 (first day Schwab serves)": sum(1 for f in firsts if f <= "1985-01-02"),
        "1985-1999": sum(1 for f in firsts if "1985-01-02" < f <= "1999-12-31"),
        "2000-2009": sum(1 for f in firsts if "2000-01-01" <= f <= "2009-12-31"),
        "2010-2018": sum(1 for f in firsts if "2010-01-01" <= f <= "2018-12-31"),
        "2019 on": sum(1 for f in firsts if f >= "2019-01-01")}
    st["pre2019_names"] = sum(1 for f in firsts if f < "2019-01-01")
    st["build_names_with_200_bars"] = sum(1 for s, d in data_build.items() if s in set(uni) and len(d.dates) > SMA_DAYS)
    st["spy_first"] = m.get("SPY", {}).get("first")
    st["median_first"] = firsts[len(firsts) // 2] if firsts else None
    st["adj_suspect_names"] = sum(1 for d in data_build.values() if d.nonpos)
    return st


NOTE = "all 3 exits X1,X2,X3 together; RULES_SWING.md with amendment A1"


def run(final: bool = False):
    OUT.mkdir(parents=True, exist_ok=True)
    syms = universe()
    if final:
        open_sealed(NOTE)                      # logged before any sealed bar is loaded
        start, end, tag = SEALED_START, SEALED_END, "sealed"
    else:
        start, end, tag = dt.date(1900, 1, 1), BUILD_END, "build"
    data, dropped = load_all(end, syms + ["SPY"])
    assert_no_sealed(data, end)
    spy = data.pop("SPY", None)
    sessions = nyse_sessions(data, spy, start, end)
    start = sessions[0]
    summary = {"window": tag, "start": str(start), "end": str(sessions[-1]), "sessions": len(sessions),
               "names_loaded": len(data), "bad_bars_dropped": dropped, "exits": {}, "stress": {},
               "screen": screen_counts(data, start, end)}
    res, ctrl = run_window(data, start, end, COST, True, sessions)
    res_s, _ = run_window(data, start, end, STRESS, False, sessions)
    for x in EXITS:
        summary["exits"][x] = summarize(res[x], data, sessions, ctrl[x]["means"], ctrl[x]["means_pct"])
        summary["exits"][x]["ctrl_empty_pools"] = ctrl[x]["empty_pools"]
        summary["exits"][x]["ctrl_pool_mean_pct"] = 100 * ctrl[x]["pool_mean_pct"]
        summary["exits"][x]["diag"] = diagnostics(res[x], data, sessions)
        summary["stress"][x] = {k: v for k, v in summarize(res_s[x], data, sessions).items() if k != "per_year"}
        pd.DataFrame(res[x]).to_csv(OUT / f"{tag}_trades_{x}.csv", index=False)
    clean_names = [s for s, d in data.items() if not d.nonpos]
    summary["bh_ew"] = bh(data, sessions, clean_names, screened=True)
    if spy is not None:
        spy_sess = [d for d in sessions if d >= spy.dates[0]]
        summary["bh_spy"] = bh({"SPY": spy}, spy_sess, ["SPY"])
        summary["bh_ew_spy_years"] = bh(data, spy_sess, clean_names, screened=True)
        summary["bh_ew_spy_years_raw"] = bh(data, spy_sess, clean_names)
        summary["spy_years"] = {}
        for x in EXITS:
            tr = [t for t in res[x] if t["entry_date"] >= spy_sess[0]]
            mtm = mtm_daily(tr, data, spy_sess)
            summary["spy_years"][x] = {"trades": len(tr), "sharpe_mtm": bt.sharpe(mtm.tolist())}
    summary["depth"] = depth_report(data) if not final else None
    summary["n_signals_total"] = len(res["X1"])
    bt.write_json(OUT / f"{tag}_summary.json", summary)
    json.dump({x: {"r": ctrl[x]["means"], "pct": ctrl[x]["means_pct"]} for x in EXITS},
              open(OUT / f"{tag}_control_means.json", "w"))
    return summary


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--final", action="store_true", help="open the SEALED window once (logged); never during build")
    a = ap.parse_args()
    s = run(final=a.final)
    import report                                   # renders from the saved JSON, the same path as `report.py --sealed`
    if a.final:
        report.write_sealed(report.load_summary("sealed"))
    else:
        report.write(report.load_summary("build"))
    print(json.dumps({x: {k: s["exits"][x][k] for k in ("trades", "avg_pct", "ctrl_pctl_pct", "avg_r", "sharpe_mtm")}
                      for x in EXITS}, default=str, indent=1))


if __name__ == "__main__":
    main()
