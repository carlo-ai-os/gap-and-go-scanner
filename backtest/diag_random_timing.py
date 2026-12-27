"""Diagnostic, not a pass rule: is the RULES.md §6.3 random-entry control helped by knowing the day?

The control draws random signal bars on the ticker-days where V0 fired. Those are days that later
broke above the premarket high and the high of day, so a random bar drawn BEFORE the real signal
buys ahead of a breakout that is known to come. This script splits the control into draws before
and at-or-after the real signal bar and reports where V0's average sits against each.

Same stop rule, exits and costs as the control (gap_and_go.simulate_exits, stop = low of day through the
random bar - 1%). Reads out/v0_<window>_trades.csv; never opens a window by itself (the sealed
trades file exists only after run_v0.py --final logged its single open).

  python3 backtest/diag_random_timing.py
"""
from __future__ import annotations

import datetime as dt
import random
import sys
import zlib
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import bt                                    # noqa: E402
import config as C                           # noqa: E402
import gap_and_go                                   # noqa: E402
from market_calendar import session_close    # noqa: E402

DRAWS = 200


def rth_for(sym, day):
    b = bt.m5(sym)
    return gap_and_go.rth_bars(b, day, session_close(day))


def draws(rth, day, idxs, seed):
    rng = random.Random(seed)
    lows = rth["low"].to_numpy(dtype=float)
    fc = gap_and_go.force_close_time(day, session_close(day))
    out = []
    for _ in range(DRAWS):
        for _t in range(20):
            i = rng.choice(idxs)
            r = gap_and_go.simulate_exits(rth, i + 1, gap_and_go.stop_from_lod(float(lows[:i + 1].min())), mode="swing_trail",
                                   force_close=fc, slippage_pct=C.SLIPPAGE_PCT_PER_SIDE)
            if r["status"] == "ok":
                out.append(r["r_multiple"])
                break
    return out


def run(window):
    p = bt.OUT / f"v0_{window}_trades.csv"
    if not p.exists():
        return None
    t = pd.read_csv(p)
    before, after = [], []
    for row in t.itertuples():
        day = dt.date.fromisoformat(row.date)
        rth = rth_for(row.symbol, day)
        idxs = gap_and_go.signal_indices_in_window(rth, day, session_close(day))
        sig = rth.index.searchsorted(pd.Timestamp(f"{row.date} {row.signal_bar}", tz=bt.ET))
        seed = zlib.crc32(f"{row.date}|{row.symbol}|diag".encode())
        b = [i for i in idxs if i < sig]
        a = [i for i in idxs if i >= sig]
        before.append(draws(rth, day, b, seed) if b else [])
        after.append(draws(rth, day, a, seed + 1) if a else [])

    def avgs(per):
        per = [x for x in per if x]
        return [sum(x[k % len(x)] for x in per) / len(per) for k in range(DRAWS)] if per else []
    real = float(t["r_net"].mean())
    ab, aa = avgs(before), avgs(after)
    return {"window": window, "trades": len(t), "real_avg_r": real,
            "before_signal_mean": bt.mean(ab), "before_signal_pctl": bt.percentile_of(real, ab),
            "after_signal_mean": bt.mean(aa), "after_signal_pctl": bt.percentile_of(real, aa),
            "trades_with_before_bars": sum(1 for x in before if x)}


def main():
    b = run("build")
    s = None
    if (bt.OUT / "v0_sealed_trades.csv").exists():
        bt.sealed_read("diag", ["G001"])
        s = run("sealed")
    res = [r for r in (b, s) if r]
    bt.write_json(bt.OUT / "diag_random_timing.json", {"draws": DRAWS, "results": res})
    for r in res:
        print(r)


if __name__ == "__main__":
    main()
