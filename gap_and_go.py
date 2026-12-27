"""Gap and Go: the six filters (D1-D3, I1-I3) and the exit simulator, as pure functions.

No Schwab, no network, no clock. Everything takes DataFrames so scanner_b.py, score_eod.py
and backtest/ import the same code.

Data shapes
  bars   intraday DataFrame, DatetimeIndex tz-aware America/New_York = the bar's START time,
         columns open/high/low/close/volume. May hold several days and extended hours
         (overnight, premarket, after hours); every function filters what it needs.
  daily  daily DataFrame, DatetimeIndex of naive midnight dates (one row per session),
         columns open/high/low/close/volume (Schwab daily = regular-hours OHLC).

Formulas (numbers in config.py):
  premarket high  highest high of bars starting 04:00 <= t < 09:30 ET on the day
  D1              signal price > prior session's daily high
  D2              prior session's close > SMA(200) of the 200 closes ending the prior session
  D3              (09:30 open - prior close) / prior close * 100 >= 3; 09:30 open = open of the first
                  regular-hours bar, falling back to the daily open
  I1              signal price > premarket high
  I2              signal price > highest high of today's regular-hours bars BEFORE the signal bar
  I3              cum regular-hours volume through the signal bar's end / mean of the same
                  cum-to-time-of-day over the 14 prior sessions >= 2
  signal price    close of the last CLOSED 5-min bar (decide on a closed bar)
  stop            low of day (regular-hours low through the signal bar) * (1 - 1%)
  entry (scoring) open of the next 5-min bar after the signal bar
"""
from __future__ import annotations

import datetime as dt
import math
from typing import Optional

import pandas as pd

import config as C
from market_calendar import ET, at, hm, session_close

BAR = dt.timedelta(minutes=C.BAR_MINUTES)


# ----------------------------------------------------------------- slicing helpers

_IDX_CACHE: dict = {}          # id(index) -> (index, dates, times); speed only (backtest calls these per bar)
_IDX_CACHE_MAX = 16


def _local_parts(bars: pd.DataFrame):
    """(dates, times) of bars.index, cached per index object. A pandas Index is immutable and
    the cache keeps a reference to it, so an id is never reused while its entry lives."""
    ix = bars.index
    hit = _IDX_CACHE.get(id(ix))
    if hit is not None and hit[0] is ix:
        return hit[1], hit[2]
    parts = (ix.date, ix.time)
    if len(_IDX_CACHE) >= _IDX_CACHE_MAX:
        _IDX_CACHE.pop(next(iter(_IDX_CACHE)))
    _IDX_CACHE[id(ix)] = (ix,) + parts
    return parts


def _day_mask(bars: pd.DataFrame, day: dt.date):
    return _local_parts(bars)[0] == day


def _tod(bars: pd.DataFrame):
    return _local_parts(bars)[1]


def rth_bars(bars: pd.DataFrame, day: dt.date, close: dt.time = dt.time(16, 0)) -> pd.DataFrame:
    """Regular-hours bars of `day`: start in [09:30, close)."""
    if bars.empty:
        return bars
    tod = _tod(bars)
    m = _day_mask(bars, day) & (tod >= dt.time(9, 30)) & (tod < close)
    return bars[m]


def closed_bars(bars: pd.DataFrame, upto: dt.datetime) -> pd.DataFrame:
    """Bars whose end (start + bar length) is <= upto."""
    if bars.empty:
        return bars
    return bars[bars.index + BAR <= upto]


def premarket_bars(bars: pd.DataFrame, day: dt.date, upto: Optional[dt.datetime] = None) -> pd.DataFrame:
    """Bars of `day` starting 04:00 <= t < 09:30 ET (config PM_WINDOW_*); optionally closed by `upto`."""
    if bars.empty:
        return bars
    tod = _tod(bars)
    m = _day_mask(bars, day) & (tod >= hm(C.PM_WINDOW_START)) & (tod < hm(C.PM_WINDOW_END))
    out = bars[m]
    return closed_bars(out, upto) if upto is not None else out


def premarket_high(bars, day, upto=None) -> Optional[float]:
    pm = premarket_bars(bars, day, upto)
    return None if pm.empty else float(pm["high"].max())


def premarket_volume(bars, day, upto=None) -> float:
    pm = premarket_bars(bars, day, upto)
    return float(pm["volume"].sum()) if not pm.empty else 0.0


def premarket_last(bars, day, upto=None) -> Optional[float]:
    pm = premarket_bars(bars, day, upto)
    return None if pm.empty else float(pm["close"].iloc[-1])


def prior_daily(daily: pd.DataFrame, day: dt.date) -> pd.DataFrame:
    return daily[daily.index < pd.Timestamp(day)]


def gap_pct(price: float, prior_close: float) -> float:
    return (price - prior_close) / prior_close * 100.0


# ----------------------------------------------------------------- the six filters

def d1_above_prior_high(price: float, daily: pd.DataFrame, day: dt.date):
    p = prior_daily(daily, day)
    if p.empty:
        return False, None, "D1 no prior session"
    hi = float(p["high"].iloc[-1])
    ok = price > hi
    return ok, hi, f"D1 price {price:.2f} {'>' if ok else '<='} prior high {hi:.2f}"


def d2_prior_close_above_sma(daily: pd.DataFrame, day: dt.date, n: int = C.D2_SMA_DAYS):
    p = prior_daily(daily, day)
    if len(p) < n:
        return False, None, f"D2 only {len(p)} prior sessions (< {n})"
    sma = float(p["close"].iloc[-n:].mean())
    pc = float(p["close"].iloc[-1])
    ok = pc > sma
    return ok, sma, f"D2 prior close {pc:.2f} {'>' if ok else '<='} SMA{n} {sma:.2f}"


def open_930(bars: pd.DataFrame, daily: pd.DataFrame, day: dt.date,
             upto: Optional[dt.datetime] = None) -> Optional[float]:
    """The 09:30 bar's open; if the stock opened late (a halt), the open of the first
    regular-hours bar (the reopen print); only then the daily open. With `upto`, only bars
    closed by then count, so the value is the same live, in replay and in the backtest."""
    r = rth_bars(bars, day)
    if upto is not None:
        r = closed_bars(r, upto)
    if not r.empty:
        return float(r["open"].iloc[0])
    d = daily[daily.index == pd.Timestamp(day)]
    return float(d["open"].iloc[0]) if not d.empty else None


def d3_gap(bars, daily, day, min_gap: float = C.D3_MIN_GAP_PCT, upto: Optional[dt.datetime] = None):
    p = prior_daily(daily, day)
    o = open_930(bars, daily, day, upto)
    if p.empty or o is None:
        return False, None, "D3 no open or no prior close"
    g = gap_pct(o, float(p["close"].iloc[-1]))
    ok = g >= min_gap
    return ok, g, f"D3 gap {g:+.2f}% {'>=' if ok else '<'} {min_gap}%"


def i1_above_pm_high(price: float, pmh: Optional[float]):
    if pmh is None:
        return False, None, "I1 no premarket bars"
    ok = price > pmh
    return ok, pmh, f"I1 price {price:.2f} {'>' if ok else '<='} PM high {pmh:.2f}"


def hod_before(rth_closed: pd.DataFrame) -> Optional[float]:
    """Regular-hours high so far, NOT counting the current (last closed) bar."""
    if len(rth_closed) < 2:
        return None
    return float(rth_closed["high"].iloc[:-1].max())


def i2_above_hod(price: float, rth_closed: pd.DataFrame):
    h = hod_before(rth_closed)
    if h is None:
        return False, None, "I2 no earlier regular-hours bar"
    ok = price > h
    return ok, h, f"I2 price {price:.2f} {'>' if ok else '<='} HOD-before {h:.2f}"


def cum_volume_to(bars: pd.DataFrame, day: dt.date, tod_end: dt.time) -> float:
    """Regular-hours volume of `day` from bars starting 09:30 <= t < tod_end."""
    r = rth_bars(bars, day, session_close(day))      # an early-close day stops at 13:00
    if r.empty:
        return 0.0
    return float(r[r.index.time < tod_end]["volume"].sum())


def rvol(bars: pd.DataFrame, day: dt.date, tod_end: dt.time, lookback: int = C.I3_RVOL_LOOKBACK):
    """(today's cum volume to tod_end) / mean(cum volume to tod_end over the `lookback` prior sessions).
    Returns (rvol or None, sessions used, today cum, baseline)."""
    if bars.empty:
        return None, 0, 0.0, 0.0
    tod = _tod(bars)
    rmask = (tod >= dt.time(9, 30)) & (tod < dt.time(16, 0))
    # full sessions only: an early-close day (13:00) would understate the baseline
    # for every time of day after 13:00, so the 14 most recent FULL prior sessions are used
    days = sorted({d for d in bars.index[rmask].date
                   if d < day and session_close(d) == dt.time(16, 0)})[-lookback:]
    today = cum_volume_to(bars, day, tod_end)
    if len(days) < lookback:
        return None, len(days), today, 0.0
    base = sum(cum_volume_to(bars, d, tod_end) for d in days) / len(days)
    if base <= 0:
        return None, len(days), today, base
    return today / base, len(days), today, base


def i3_rvol(bars, day, tod_end, min_rvol: float = C.I3_RVOL_MIN, lookback: int = C.I3_RVOL_LOOKBACK):
    rv, n, today, base = rvol(bars, day, tod_end, lookback)
    if rv is None:
        return False, None, f"I3 RVOL baseline unavailable ({n}/{lookback} prior sessions)"
    ok = rv >= min_rvol
    return ok, rv, f"I3 RVOL {rv:.2f}x {'>=' if ok else '<'} {min_rvol}x"


def vwap(rth_closed: pd.DataFrame) -> Optional[float]:
    """Session VWAP over regular-hours bars closed by the decision time: sum(typical * volume) /
    sum(volume), typical = (H + L + C) / 3. INFO only: no filter reads it."""
    if rth_closed.empty:
        return None
    v = rth_closed["volume"]
    if float(v.sum()) <= 0:
        return None
    typ = (rth_closed["high"] + rth_closed["low"] + rth_closed["close"]) / 3.0
    return float((typ * v).sum() / v.sum())


def entry_window(d: dt.date, close: dt.time = dt.time(16, 0)):
    """(earliest, latest) decision times. Early-close days keep the same offsets from the close (config.py)."""
    earliest = hm(C.EARLIEST_ENTRY)
    if close == dt.time(16, 0):
        return earliest, hm(C.LATEST_ENTRY)
    x = dt.datetime.combine(d, close) - dt.timedelta(minutes=C.EARLY_CLOSE_LATEST_ENTRY_MIN_BEFORE)
    return earliest, x.time()


def force_close_time(d: dt.date, close: dt.time = dt.time(16, 0)) -> dt.time:
    if close == dt.time(16, 0):
        return hm(C.FORCE_CLOSE)
    return (dt.datetime.combine(d, close) - dt.timedelta(minutes=C.EARLY_CLOSE_FORCE_MIN_BEFORE)).time()


def evaluate(daily: pd.DataFrame, bars: pd.DataFrame, day: dt.date, decide_at: dt.datetime,
             close: dt.time = dt.time(16, 0), *, min_gap: float = C.D3_MIN_GAP_PCT,
             sma_days: int = C.D2_SMA_DAYS, rvol_min: Optional[float] = C.I3_RVOL_MIN,
             resistance_sessions: Optional[int] = None, regime: Optional[tuple] = None) -> dict:
    """Run all six filters on the last bar closed by `decide_at`. All six must pass.

    Backtest grid parameters (backtest/RULES.md A1); every default is the live scanner's rule:
      min_gap              D3 threshold (live 3%; grid also 5%)
      sma_days             D2 SMA length (live 200; grid also 50)
      rvol_min             I3 threshold; None = I3 is computed and reported but not required
      resistance_sessions  None = off (live); n = also require price > the highest daily high of
                           the n sessions before today (filter "RES")
      regime               None = off (live); (ok, reason) from regime_ok() = filter "REGIME"
    """
    out = {"pass": False, "reasons": [], "day": day.isoformat()}
    rth_c = closed_bars(rth_bars(bars, day, close), decide_at)
    if rth_c.empty:
        out["reasons"].append("no closed regular-hours bar")
        return out
    sig = rth_c.index[-1]
    sig_end = sig + BAR
    price = float(rth_c["close"].iloc[-1])
    earliest, latest = entry_window(day, close)
    out.update(signal_bar=sig.isoformat(), signal_end=sig_end.strftime("%H:%M"), price=price)
    if decide_at - sig_end > C.SIGNAL_MAX_AGE_BARS * BAR:     # before the window check: a feed that stopped
        out["reasons"].append(f"signal bar stale (ended {sig_end:%H:%M}, decision {decide_at:%H:%M}): halt or missing bars")
        return out                                           # at 09:55 must read stale, not "outside window"
    if not (earliest <= sig_end.time() <= latest):
        out["reasons"].append(f"outside entry window {earliest:%H:%M}-{latest:%H:%M} (bar end {sig_end:%H:%M})")
        return out
    pmh = premarket_high(bars, day)
    checks = {
        "D1": d1_above_prior_high(price, daily, day),
        "D2": d2_prior_close_above_sma(daily, day, sma_days),
        "D3": d3_gap(bars, daily, day, min_gap=min_gap, upto=decide_at),
        "I1": i1_above_pm_high(price, pmh),
        "I2": i2_above_hod(price, rth_c),
        "I3": i3_rvol(bars, day, sig_end.time(), min_rvol=C.I3_RVOL_MIN if rvol_min is None else rvol_min),
    }
    if resistance_sessions:
        checks["RES"] = res_above_high(price, daily, day, resistance_sessions)
    if regime is not None:
        checks["REGIME"] = (bool(regime[0]), None, regime[1])
    skip = {"I3"} if rvol_min is None else set()
    out["filters"] = {k: bool(v[0]) for k, v in checks.items() if k not in skip}
    out["values"] = {k: v[1] for k, v in checks.items()}
    out["reasons"] = [v[2] for v in checks.values()]
    lod = float(rth_c["low"].min())
    out["lod"] = lod
    out["pmh"] = pmh
    out["rth_high"] = float(rth_c["high"].max())
    out["vwap"] = vwap(rth_c)                        # info only, computed after the filters
    out["open"] = open_930(bars, daily, day, decide_at)
    p = prior_daily(daily, day)
    out["prior_close"] = float(p["close"].iloc[-1]) if not p.empty else None
    out["stop"] = stop_from_lod(lod)
    out["pass"] = all(out["filters"].values())
    return out


# ----------------------------------------------------------------- grid variant filters (RULES.md A1)

def resistance_high(daily: pd.DataFrame, day: dt.date, sessions: int = 60) -> Optional[float]:
    """Highest daily high of the `sessions` sessions before `day`; None with fewer sessions."""
    p = prior_daily(daily, day)
    if len(p) < sessions:
        return None
    return float(p["high"].iloc[-sessions:].max())


def res_above_high(price: float, daily: pd.DataFrame, day: dt.date, sessions: int = 60):
    h = resistance_high(daily, day, sessions)
    if h is None:
        return False, None, f"RES fewer than {sessions} prior sessions"
    ok = price > h
    return ok, h, f"RES price {price:.2f} {'>' if ok else '<='} {sessions}-session high {h:.2f}"


def regime_ok(index_bars: dict, index_daily: dict, day: dt.date, at_time: dt.time = dt.time(10, 0)):
    """A1 regime, checked once at 10:00: every index's last 5-min close known by `at_time` is above its prior session's close. Missing data fails."""
    upto = at(day, at_time)
    parts, ok = [], True
    for sym in sorted(index_bars):
        r = closed_bars(rth_bars(index_bars[sym], day, session_close(day)), upto)
        p = prior_daily(index_daily[sym], day)
        if r.empty or p.empty:
            return False, f"REGIME {sym} no bars by {at_time:%H:%M} or no prior close"
        px, pc = float(r["close"].iloc[-1]), float(p["close"].iloc[-1])
        ok = ok and px > pc
        parts.append(f"{sym} {px:.2f} {'>' if px > pc else '<='} {pc:.2f}")
    return ok, "REGIME " + ", ".join(parts)


def variant_pass(ev: dict, *, min_gap: float = C.D3_MIN_GAP_PCT, trend_ok: Optional[bool] = None,
                 rvol_on: bool = True, resistance_on: bool = False) -> bool:
    """Grid shortcut: from ONE evaluate(..., resistance_sessions=n) result, whether an entry
    variant passes. trend_ok None = ev's own D2; else the variant's day-level trend (SMA50 and
    regime). Equals evaluate(...) with the same settings (tests/test_grid.py)."""
    f = ev.get("filters")
    if not f:
        return False
    g = ev["values"]["D3"]
    ok = f["D1"] and f["I1"] and f["I2"] and g is not None and g >= min_gap
    ok = ok and (f["D2"] if trend_ok is None else bool(trend_ok))
    if rvol_on:
        ok = ok and f["I3"]
    if resistance_on:
        ok = ok and f["RES"]
    return bool(ok)


# ----------------------------------------------------------------- VWAP-pullback entry (RULES.md A3)

W_DAILY_FILTERS = ("prior_high", "res60")        # A3: (a) price > yesterday's high, (b) price > 60-session high


def vwap_pullback(rth_closed: pd.DataFrame, near_pct: float = 0.0):
    """A3 entry W on regular-hours bars closed by the decision time (the last one = signal bar):
    the previous bar closed above session VWAP (through that bar), and the signal bar's low is at
    or below VWAP (through the signal bar) while it closes above it. Returns (ok, vwap, reason).
    near_pct > 0 (A5 diagnostic, backtest only): the low may sit up to near_pct % above VWAP,
    i.e. low <= VWAP * (1 + near_pct / 100), with the close still above VWAP itself.
    near_pct = 0 is the A3 touch rule exactly."""
    if len(rth_closed) < 2:
        return False, None, "W fewer than 2 regular-hours bars"
    v_prev, v_sig = vwap(rth_closed.iloc[:-1]), vwap(rth_closed)
    if v_prev is None or v_sig is None:
        return False, None, "W no volume for VWAP"
    pc = float(rth_closed["close"].iloc[-2])
    lo, c = float(rth_closed["low"].iloc[-1]), float(rth_closed["close"].iloc[-1])
    if near_pct == 0:
        ok = pc > v_prev and lo <= v_sig < c
        return ok, v_sig, (f"W prev close {pc:.2f} {'>' if pc > v_prev else '<='} VWAP {v_prev:.2f}; "
                           f"bar low {lo:.2f} / close {c:.2f} vs VWAP {v_sig:.2f}")
    band = v_sig * (1 + near_pct / 100.0)
    ok = pc > v_prev and lo <= band and v_sig < c
    return ok, v_sig, (f"W prev close {pc:.2f} {'>' if pc > v_prev else '<='} VWAP {v_prev:.2f}; "
                       f"bar low {lo:.2f} vs band {band:.2f} (VWAP +{near_pct:g}%) / close {c:.2f} "
                       f"vs VWAP {v_sig:.2f}")


def evaluate_vwap(daily: pd.DataFrame, bars: pd.DataFrame, day: dt.date, decide_at: dt.datetime,
                  close: dt.time = dt.time(16, 0), *, daily_filter: str = "prior_high",
                  min_gap: float = C.D3_MIN_GAP_PCT, resistance_sessions: int = 60,
                  near_pct: float = 0.0) -> dict:
    """A3 VWAP-pullback check on the last bar closed by `decide_at` (backtest only; the live
    scanner never calls it). Same staleness and entry-window gates as evaluate(). Filters: D2
    (SMA200), D3 (open gap), W (vwap_pullback) and the daily filter: "prior_high" = D1, "res60" =
    RES. D1 and RES are both reported; `pass` uses the chosen one. stop = signal-bar low * 0.99.
    near_pct is passed to vwap_pullback (A5 diagnostic; 0 = the A3 touch rule)."""
    if daily_filter not in W_DAILY_FILTERS:
        raise ValueError(daily_filter)
    out = {"pass": False, "reasons": [], "day": day.isoformat()}
    rth_c = closed_bars(rth_bars(bars, day, close), decide_at)
    if rth_c.empty:
        out["reasons"].append("no closed regular-hours bar")
        return out
    sig = rth_c.index[-1]
    sig_end = sig + BAR
    price = float(rth_c["close"].iloc[-1])
    earliest, latest = entry_window(day, close)
    out.update(signal_bar=sig.isoformat(), signal_end=sig_end.strftime("%H:%M"), price=price)
    if decide_at - sig_end > C.SIGNAL_MAX_AGE_BARS * BAR:
        out["reasons"].append(f"signal bar stale (ended {sig_end:%H:%M}, decision {decide_at:%H:%M}): halt or missing bars")
        return out
    if not (earliest <= sig_end.time() <= latest):
        out["reasons"].append(f"outside entry window {earliest:%H:%M}-{latest:%H:%M} (bar end {sig_end:%H:%M})")
        return out
    checks = {
        "D1": d1_above_prior_high(price, daily, day),
        "D2": d2_prior_close_above_sma(daily, day),
        "D3": d3_gap(bars, daily, day, min_gap=min_gap, upto=decide_at),
        "RES": res_above_high(price, daily, day, resistance_sessions),
        "W": vwap_pullback(rth_c, near_pct=near_pct),
    }
    out["filters"] = {k: bool(v[0]) for k, v in checks.items()}
    out["values"] = {k: v[1] for k, v in checks.items()}
    out["reasons"] = [v[2] for v in checks.values()]
    out["signal_low"] = float(rth_c["low"].iloc[-1])
    out["lod"] = float(rth_c["low"].min())
    out["pmh"] = premarket_high(bars, day)
    out["stop"] = initial_stop(out["lod"], rule="signal_bar_low", bar_low=out["signal_low"])
    out["pass"] = vwap_variant_pass(out, daily_filter)
    return out


def vwap_variant_pass(ev: dict, daily_filter: str = "prior_high") -> bool:
    """Whether an evaluate_vwap() result passes with daily filter (a) "prior_high" or (b) "res60"."""
    f = ev.get("filters")
    if not f:
        return False
    return bool(f["D2"] and f["D3"] and f["W"] and (f["D1"] if daily_filter == "prior_high" else f["RES"]))


# ----------------------------------------------------------------- sizing

def stop_from_lod(lod: float, pct: float = C.STOP_LOD_PCT) -> float:
    return lod * (1 - pct / 100.0)


STOP_RULE = {"swing_trail": "lod", "baseline": "lod", "ema_trail": "lod_or_pmh", "wide_targets": "lod_or_pmh",
             "vw": "signal_bar_low"}          # A3: every W cell starts at the signal bar's low * 0.99
EXIT_TARGETS_R = {"ema_trail": (1.0, 2.0),             # 1/3 at +1R, 1/3 at +2R, last 1/3 on the 21-EMA
                  "wide_targets": (1.3, 3.0)}         # the same with wider targets, 1.3R / 3.0R
EMA_TRAIL_SPAN = 21                              # bars in the EMA that trails the last third
OVERNIGHT_TOP_FRACTION = 0.25                    # overnight hold only after a close in the top 25% of the day's range


def initial_stop(lod: float, pmh: Optional[float] = None, rule: str = "lod",
                 bar_low: Optional[float] = None) -> float:
    """"lod": low of day - 1% (swing-trail, live). "lod_or_pmh": 1% below the lower of the
    premarket high and the low of day (ema_trail, wide_targets). "signal_bar_low": 1% below the
    signal bar's low (A3 VWAP pullback)."""
    if rule == "signal_bar_low":
        return stop_from_lod(bar_low)
    if rule == "lod":
        return stop_from_lod(lod)
    if rule == "lod_or_pmh":
        return stop_from_lod(min(lod, pmh) if pmh is not None else lod)
    raise ValueError(rule)


def size_shares(price: float, stop: float, account: float = C.REFERENCE_ACCOUNT_USD,
                risk_pct: float = C.RISK_PER_TRADE_PCT, max_pos_pct: float = C.MAX_POSITION_PCT) -> int:
    """min(floor(risk$ / R), floor(account * 10% / price)); 0 if R <= 0."""
    r = price - stop
    if r <= 0 or price <= 0:
        return 0
    return int(max(0, min(math.floor(account * risk_pct / 100.0 / r),
                          math.floor(account * max_pos_pct / 100.0 / price))))


# ----------------------------------------------------------------- exit simulator

def is_swing_low(lows, j: int, k: int = C.SWING_BARS_EACH_SIDE) -> bool:
    """Low at j strictly lower than the k bars before AND the k bars after."""
    if j - k < 0 or j + k >= len(lows):
        return False
    lj = lows[j]
    return all(lj < lows[x] for x in range(j - k, j)) and all(lj < lows[x] for x in range(j + 1, j + k + 1))


def ema_line(bars: pd.DataFrame, day: dt.date, close: dt.time = dt.time(16, 0), span: int = EMA_TRAIL_SPAN):
    """EMA(span) of regular-hours 5-min closes, carried over from the earlier sessions in `bars`,
    returned for `day`'s regular-hours bars (aligned with rth_bars(bars, day, close))."""
    import numpy as np
    sess = sorted({d for d in bars.index.date if d <= day})
    parts = []
    for d in sess:
        r = rth_bars(bars, d, close if d == day else session_close(d))
        if len(r):
            parts.append(r["close"])
    if not parts:
        return np.array([])
    e = pd.concat(parts).ewm(span=span, adjust=False).mean()
    return e[e.index.date == day].to_numpy(dtype=float)


def vwap_line(day_bars: pd.DataFrame):
    """Session VWAP through each bar of one day's regular-hours bars (vwap() on bars[:i+1]);
    NaN while no volume has traded."""
    import numpy as np
    v = day_bars["volume"].to_numpy(dtype=float)
    typ = ((day_bars["high"] + day_bars["low"] + day_bars["close"]) / 3.0).to_numpy(dtype=float)
    cv = np.cumsum(v)
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.where(cv > 0, np.cumsum(typ * v) / cv, np.nan)


def overnight_keep(highs, lows, closes, i: int, entry: float) -> bool:
    """GRID_PLAN "Overnight hold": at the force-close bar i, keep the rest only if the bar before
    it (15:45) closed above entry and in the top 25% of the day's regular-hours range so far."""
    if i < 1:
        return False
    last = closes[i - 1]
    hi, lo = max(highs[:i]), min(lows[:i])
    return bool(last > entry and hi > lo and last >= lo + (1 - OVERNIGHT_TOP_FRACTION) * (hi - lo))


def simulate_exits(day_bars: pd.DataFrame, entry_idx: int, stop: float, mode: str = C.EXIT_MODE,
                   force_close: dt.time = hm(C.FORCE_CLOSE), entry_price: Optional[float] = None,
                   slippage_pct: float = 0.0, commission_per_share: float = 0.0, *,
                   ema=None, overnight: bool = False, next_open: Optional[float] = None, vwap_l=None) -> dict:
    """Walk one day's regular-hours 5-min bars from the entry bar (backtest/RULES.md §1, §4, §5).

    day_bars   regular-hours bars of ONE day, in order (positional index used for swing lows)
    entry_idx  position of the entry bar; entry = its open unless entry_price is given
    stop       initial stop (regular-hours low of day through the signal bar * 0.99)
    mode       "swing_trail"  1/3 sold by a resting limit at entry + 0.75R, then the stop goes to
                             entry * 0.99; at entry + 1R the stop goes to entry; after that it
                             trails under 2/2 swing lows (swing low - 0.01, up only); flat at 15:51
               "baseline"    same entry and initial stop; no partial, no break-even, no trail;
                             flat at 15:51 (RULES.md §1 baseline)
               "ema_trail"   backtest grid exit set P: three legs under a stop that
                             never moves: 1/3 by a resting limit at +1R, 1/3 at +2R, the last 1/3
                             sold at the next bar's open after a bar closes below the 21-EMA
               "wide_targets" grid exit set V: the same with the limits at +1.3R and +3.0R
               "vw"          A3 exit VW: everything sold at the next bar's open after a bar
                             closes below session VWAP (vwap_l, else vwap_line(day_bars));
                             the hard stop never moves
               (the caller passes the stop: initial_stop(lod, pmh, STOP_RULE[mode]))
    Grid options (RULES.md A1; defaults = live):
      ema        EMA line aligned with day_bars for ema_trail/wide_targets (ema_line); None = from day_bars
      overnight  at the force-close bar, keep the rest if overnight_keep(); the stop and
                 targets stay live to the session's last bar; the rest is sold at next_open
                 (the next session's 09:30 open, slipped). No next_open = flat as usual.
    Conventions
      - The stop as it stood at the bar's open is checked first. A bar that reaches both the
        stop and the unfilled 0.75R level is a stop, flagged ambiguous (RULES.md §5).
      - A bar opening through the stop fills at its open (minus slippage).
      - Stop moves and trail updates count from the bar after the one that triggers them.
      - A swing low (strictly below the 2 bars on each side) counts only once the 2nd bar
        after it has closed.
      - The 0.75R limit fills at the level, or at the bar's open if the bar opens above it;
        it does not slip (RULES.md §4).
      - Force close: the bar whose span contains force_close (the 15:50 bar for 15:51) exits
        everything at its open.
      - Slippage (percent per side) applies to the entry, stop exits, gap fills and the time exit.
    R = entry - initial stop, from unslipped prices. gross_r uses unslipped prices;
    r_multiple is after slippage and commission (per share, each side).
    """
    if mode not in ("swing_trail", "baseline", "ema_trail", "wide_targets", "vw"):
        raise ValueError(mode)
    bars = day_bars
    if entry_idx is None or entry_idx >= len(bars):
        return {"status": "no_entry_bar"}
    opens, highs, lows, closes = (bars[c].to_numpy(dtype=float) for c in ("open", "high", "low", "close"))
    times = list(bars.index)
    entry = float(opens[entry_idx]) if entry_price is None else float(entry_price)
    R = entry - stop
    if R <= 0:
        return {"status": "entry_at_or_below_stop", "entry": entry, "stop": stop}
    s = slippage_pct / 100.0
    remaining, exits = 1.0, []
    cur_stop = stop
    partial = be = ambiguous = held = False
    latest_swing = None
    mfe = mae = 0.0
    k = C.SWING_BARS_EACH_SIDE
    legs = mode in EXIT_TARGETS_R
    if legs:
        t1, t2 = (entry + x * R for x in EXIT_TARGETS_R[mode])
        if ema is None:
            ema = bars["close"].ewm(span=EMA_TRAIL_SPAN, adjust=False).mean().to_numpy(dtype=float)
        open_legs = {"t1": True, "t2": True, "trail": True}
        trail_next = False
        third = 1.0 / 3.0
    elif mode == "vw":
        if vwap_l is None:
            vwap_l = vwap_line(bars)
        vw_next = False
    else:
        lvl_p, lvl_b = entry + C.PARTIAL_R * R, entry + C.BREAKEVEN_R * R
        for j in range(2 * k, entry_idx):      # swings confirmed by bars closed before the entry bar
            if is_swing_low(lows, j - k):
                latest_swing = lows[j - k]

    def out(px, frac, why, i, slip=True, t=None):
        exits.append({"time": t or times[i].strftime("%H:%M"), "price": round(float(px), 4),
                      "fill": round(float(px) * (1 - s) if slip else float(px), 4),
                      "fraction": round(frac, 4), "reason": why})

    for i in range(entry_idx, len(bars)):
        if not held and (times[i] + BAR).time() > force_close:
            if overnight and next_open is not None and overnight_keep(highs, lows, closes, i, entry):
                held = True                    # keep managing to the session's last bar, sell at next_open
            else:
                out(opens[i], remaining, "force_close", i)
                remaining = 0.0
                break
        mfe = max(mfe, (highs[i] - entry) / R)
        mae = min(mae, (lows[i] - entry) / R)
        if mode == "vw":
            if opens[i] <= cur_stop:
                out(opens[i], remaining, "stop_gap", i)
                remaining = 0.0
                break
            if vw_next:
                out(opens[i], remaining, "vwap_close_below", i)
                remaining = 0.0
                break
            if lows[i] <= cur_stop:
                out(cur_stop, remaining, "stop", i)
                remaining = 0.0
                break
            vw_next = bool(closes[i] < vwap_l[i])
            continue
        if legs:
            # the EMA leg sells at this open after the last bar closed below the EMA
            if trail_next and open_legs["trail"] and opens[i] > cur_stop:
                out(opens[i], third, "ema_trail", i)
                remaining -= third
                open_legs["trail"] = False
                if remaining <= 1e-9:
                    remaining = 0.0
                    break
            if opens[i] <= cur_stop:
                out(opens[i], remaining, "stop_gap", i)
                remaining = 0.0
                break
            if lows[i] <= cur_stop:
                ambiguous = (open_legs["t1"] and highs[i] >= t1) or (open_legs["t2"] and highs[i] >= t2)
                out(cur_stop, remaining, "stop", i)
                remaining = 0.0
                break
            for leg, lvl, why in (("t1", t1, "target_1"), ("t2", t2, "target_2")):
                if open_legs[leg] and highs[i] >= lvl:
                    out(max(lvl, opens[i]), third, why, i, slip=False)
                    remaining -= third
                    open_legs[leg] = False
            if remaining <= 1e-9:
                remaining = 0.0
                break
            trail_next = open_legs["trail"] and closes[i] < ema[i]
            continue
        # 1) the stop first
        if opens[i] <= cur_stop:
            out(opens[i], remaining, "stop_gap", i)
            remaining = 0.0
            break
        if lows[i] <= cur_stop:
            ambiguous = mode == "swing_trail" and not partial and highs[i] >= lvl_p
            out(cur_stop, remaining, "stop" if cur_stop == stop else "be_or_trail_stop", i)
            remaining = 0.0
            break
        if mode == "baseline":
            continue
        # 2) targets; new stops apply from the next bar
        new_stop = cur_stop
        if not partial and highs[i] >= lvl_p:
            out(max(lvl_p, opens[i]), C.PARTIAL_FRACTION, "partial_0.75R", i, slip=False)
            remaining -= C.PARTIAL_FRACTION
            partial = True
            new_stop = max(new_stop, entry * C.PARTIAL_STOP_MULT)
        if not be and highs[i] >= lvl_b:
            be = True
            new_stop = max(new_stop, entry)
        # 3) swing-low trail after break-even (confirmed once the 2nd bar after it has closed)
        if is_swing_low(lows, i - k):
            latest_swing = lows[i - k]
        if be and latest_swing is not None:
            cand = latest_swing - C.TRAIL_OFFSET
            if latest_swing > new_stop and cand > new_stop:
                new_stop = cand
        cur_stop = new_stop
    if remaining > 1e-9:
        i = len(bars) - 1
        if held:
            out(next_open, remaining, "overnight_open", i, t="next 09:30")
        else:
            out(closes[i], remaining, "end_of_data", i)
        remaining = 0.0
    gross = sum(e["fraction"] * (e["price"] - entry) for e in exits) / R
    net = sum(e["fraction"] * (e["fill"] - entry * (1 + s)) for e in exits) - commission_per_share * 2.0
    return {"status": "ok", "mode": mode, "entry": entry, "entry_time": times[entry_idx].strftime("%H:%M"),
            "stop": stop, "R": R, "exits": exits, "gross_r": gross, "r_multiple": net / R,
            "final_stop": cur_stop, "mfe_r": mfe, "mae_r": mae, "ambiguous": ambiguous, "held_overnight": held}


def signal_indices_in_window(day_bars: pd.DataFrame, day: dt.date, close: dt.time = dt.time(16, 0)) -> list:
    """Positions of bars whose END is inside the entry window and that have a next bar."""
    earliest, latest = entry_window(day, close)
    out = []
    for i, t in enumerate(day_bars.index[:-1]):
        e = (t + BAR).time()
        if earliest <= e <= latest:
            out.append(i)
    return out


def random_entry_control(day_bars: pd.DataFrame, day: dt.date, n: int = 500, seed: int = 0,
                         close: dt.time = dt.time(16, 0), mode: str = "swing_trail",
                         slippage_pct: float = 0.0, max_tries: int = 20, *, pmh: Optional[float] = None,
                         ema=None, overnight: bool = False, next_open: Optional[float] = None,
                         stop_rule: Optional[str] = None) -> list:
    """RULES.md §6 rule 3 / §10: n random signal bars closing in the entry window on this
    ticker-day; entry at the next bar's open, stop = low of day (through the signal bar) - 1%,
    the same exits and costs. A draw with entry at or below its stop is redrawn. Returns the
    list of net R (may be shorter than n if valid draws run out). Grid options (defaults = live):
    the stop follows STOP_RULE[mode] (pmh used by ema_trail/wide_targets); ema / overnight / next_open
    pass through to simulate_exits. stop_rule overrides STOP_RULE[mode] (A3: R and E exits on
    the W stop use "signal_bar_low", the random bar's own low * 0.99)."""
    import random
    rng = random.Random(seed)
    idxs = signal_indices_in_window(day_bars, day, close)
    if not idxs:
        return []
    lows = day_bars["low"].to_numpy(dtype=float)
    fc = force_close_time(day, close)
    out = []
    for _ in range(n):
        for _try in range(max_tries):
            i = rng.choice(idxs)
            stop = initial_stop(float(lows[:i + 1].min()), pmh, stop_rule or STOP_RULE[mode], bar_low=float(lows[i]))
            r = simulate_exits(day_bars, i + 1, stop, mode=mode, force_close=fc, slippage_pct=slippage_pct,
                               ema=ema, overnight=overnight, next_open=next_open)
            if r["status"] == "ok":
                out.append(r["r_multiple"])
                break
    return out


def entry_index_after_signal(day_bars: pd.DataFrame, signal_bar_start) -> Optional[int]:
    """Position of the bar right after the signal bar (the scoring entry bar)."""
    ts = pd.Timestamp(signal_bar_start)
    if ts.tzinfo is None:
        ts = ts.tz_localize(ET)
    nxt = ts + BAR
    pos = day_bars.index.searchsorted(nxt)
    if pos >= len(day_bars) or day_bars.index[pos] != nxt:
        return None if pos >= len(day_bars) else int(pos)
    return int(pos)
