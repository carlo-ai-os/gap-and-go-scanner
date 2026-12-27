"""V0: the frozen gap and go spec, exactly per backtest/RULES.md §1-§6, §9.

  python3 backtest/run_v0.py --build-only   # build window only, to out/ (no RESULTS.md)
  python3 backtest/run_v0.py --final        # build -> verdict into RESULTS.md -> open the
                                                     # sealed window once (out/sealed_open.log) -> RESULTS.md

Filters: gap_and_go.evaluate at every scanner-B mark 10:05..15:30 on scanner A's 09:25 list; one alert
per ticker per day (the first mark that passes). Exits: gap_and_go.simulate_exits "swing_trail", the
function score_eod.py calls, with config's costs. Random control: gap_and_go.random_entry_control.
"""
from __future__ import annotations

import argparse
import datetime as dt
import math
import sys
import time
import zlib
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import bt                                    # noqa: E402
import config as C                           # noqa: E402
import gap_and_go                                   # noqa: E402

DRAWS = C.RANDOM_CONTROL_DRAWS               # RULES.md §6.3: 500
STRESS = 0.10                                # RULES.md §4 stress row
PASS_PCTL = 90.0                             # RULES.md §6.3
MAX_DD_R = 10.0                              # RULES.md §6.4: a 10% account hit at 1% risk
MIN_TRADES = 30                              # RULES.md §6.1


def find_signal(c: bt.Cand, fails: Counter):
    """First scanner-B mark at which all six filters pass, or None. Counts each failed filter."""
    for m in bt.marks(c.day, c.close):
        ev = gap_and_go.evaluate(c.daily, c.bars, c.day, m, c.close)
        if ev["pass"]:
            return m, ev
        for k, ok in (ev.get("filters") or {}).items():
            if not ok:
                fails[k] += 1
        if not ev.get("filters"):
            fails["(" + ev["reasons"][0].split(" (")[0] + ")"] += 1
    return None, None


def trade(c: bt.Cand, ev: dict, mark) -> dict:
    rth = bt.day_rth(c)
    fc = gap_and_go.force_close_time(c.day, c.close)
    idx = gap_and_go.entry_index_after_signal(rth, ev["signal_bar"])
    base = {"date": c.day.isoformat(), "symbol": c.sym, "alert_time": mark.strftime("%H:%M"),
            "signal_bar": ev["signal_bar"][11:16], "signal_price": ev["price"], "stop": ev["stop"],
            "gap_pct": round(ev["values"]["D3"], 3), "rvol": round(ev["values"]["I3"], 3)}
    if idx is None:
        return dict(base, status="no_entry_bar")
    kw = dict(force_close=fc, commission_per_share=C.COMMISSION_PER_SHARE)
    rj = gap_and_go.simulate_exits(rth, idx, ev["stop"], mode="swing_trail", slippage_pct=C.SLIPPAGE_PCT_PER_SIDE, **kw)
    if rj["status"] != "ok":
        return dict(base, status=rj["status"])
    st = gap_and_go.simulate_exits(rth, idx, ev["stop"], mode="swing_trail", slippage_pct=STRESS, **kw)
    bl = gap_and_go.simulate_exits(rth, idx, ev["stop"], mode="baseline", slippage_pct=C.SLIPPAGE_PCT_PER_SIDE, **kw)
    risk_sh = math.floor(C.REFERENCE_ACCOUNT_USD * C.RISK_PER_TRADE_PCT / 100.0 / rj["R"])
    sh = gap_and_go.size_shares(rj["entry"], ev["stop"])
    return dict(base, status="ok", entry_time=rj["entry_time"], entry=rj["entry"], R=rj["R"],
                r_net=rj["r_multiple"], r_gross=rj["gross_r"], r_stress=st["r_multiple"],
                r_baseline=bl["r_multiple"], r_baseline_gross=bl["gross_r"], ambiguous=rj["ambiguous"],
                exit_time=rj["exits"][-1]["time"], exit_date=c.day,
                exits="; ".join(f"{e['time']} {e['reason']} {e['fraction']:.2f}@{e['fill']:.4f}" for e in rj["exits"]),
                cap_binds=sh < risk_sh, mfe_r=rj["mfe_r"], mae_r=rj["mae_r"])


def random_control(c: bt.Cand) -> list:
    seed = zlib.crc32(f"{c.day.isoformat()}|{c.sym}".encode())
    return gap_and_go.random_entry_control(bt.day_rth(c), c.day, n=DRAWS, seed=seed, close=c.close, mode="swing_trail",
                                    slippage_pct=C.SLIPPAGE_PCT_PER_SIDE)


def draw_averages(per_trade: list, n: int = DRAWS) -> list:
    """Average R of draw k across the trades' ticker-days, k = 0..n-1 (RULES.md §6.3)."""
    per_trade = [x for x in per_trade if x]
    if not per_trade:
        return []
    return [sum(x[k % len(x)] for x in per_trade) / len(per_trade) for k in range(n)]


def run_window(start: dt.date, end: dt.date, label: str) -> dict:
    t0 = time.monotonic()
    log_rows = []
    cands = bt.build_candidates(start, end, log_rows)
    fails = Counter()
    trades, rnd = [], []
    by_key = {r["date"] + "|" + r["symbol"]: r for r in log_rows}
    for c in cands:
        m, ev = find_signal(c, fails)
        rec = by_key[c.key]
        if ev is None:
            rec["outcome"] = "no signal"
            continue
        t = trade(c, ev, m)
        rec["outcome"] = "signal: " + t["status"]
        if t["status"] != "ok":
            continue
        trades.append(t)
        rnd.append(random_control(c))
    # n_today: alert order inside a day (the daily trade limit is reported, not applied)
    per_day = defaultdict(list)
    for t in trades:
        per_day[t["date"]].append(t)
    for d, ts in per_day.items():
        for k, t in enumerate(sorted(ts, key=lambda x: (x["alert_time"], x["symbol"])), 1):
            t["n_today"] = k
    outcomes = Counter(bt.bucket(r["outcome"]) for r in log_rows)
    bt.write_csv(bt.OUT / f"v0_{label}_candidates.csv", log_rows)
    bt.write_csv(bt.OUT / f"v0_{label}_trades.csv", trades)
    res = summarize(trades, rnd, start, end)
    res.update(label=label, start=start.isoformat(), end=end.isoformat(), n_gap_days=len(log_rows),
               n_candidates=len(cands), outcomes=dict(outcomes), filter_fail_marks=dict(fails),
               seconds=round(time.monotonic() - t0, 1))
    bt.write_json(bt.OUT / f"v0_{label}_summary.json", res)
    return res


def rule_checks(rs: list, pctl: float, dd: float, rs_wo_top: list) -> dict:
    n = len(rs)
    return {
        "1_min_trades": {"value": n, "pass": n >= MIN_TRADES},
        "2_avg_r_net_positive": {"value": bt.mean(rs), "pass": n > 0 and bt.mean(rs) > 0},
        "3_beats_random_p90": {"value": pctl, "pass": pctl == pctl and pctl >= PASS_PCTL},
        "4_max_dd_le_10R": {"value": dd, "pass": dd <= MAX_DD_R},
        "5_not_one_ticker": {"value": bt.mean(rs_wo_top), "pass": bool(rs_wo_top) and bt.mean(rs_wo_top) > 0},
    }


def verdict(checks: dict) -> tuple:
    if not checks["1_min_trades"]["pass"]:
        return "NOT ENOUGH TRADES", [k for k, v in checks.items() if not v["pass"]]
    failed = [k for k, v in checks.items() if not v["pass"]]
    return ("PASS" if not failed else "FAIL"), failed


def summarize(trades: list, rnd: list, start: dt.date, end: dt.date) -> dict:
    trades = sorted(trades, key=lambda t: (t["exit_date"], t["exit_time"], t["symbol"]))
    rs = [t["r_net"] for t in trades]
    avgs = draw_averages(rnd)
    real = bt.mean(rs) if rs else float("nan")
    pctl = bt.percentile_of(real, avgs) if rs else float("nan")
    dd = bt.max_drawdown(rs)
    tot = defaultdict(float)
    for t in trades:
        tot[t["symbol"]] += t["r_net"]
    top = max(tot, key=tot.get) if tot else None
    wo = [t["r_net"] for t in trades if t["symbol"] != top]
    checks = rule_checks(rs, pctl, dd, wo)
    v, failed = verdict(checks)
    days = bt.sessions(start, end)
    dr = bt.daily_r(trades, days)
    per_day = Counter(t["date"] for t in trades)
    busy = [d for d, k in per_day.items() if k > C.MAX_TRADES_PER_DAY]
    first5 = [t["r_net"] for t in trades if t["n_today"] <= C.MAX_TRADES_PER_DAY]
    gap_syms = sorted({t["symbol"] for t in trades})
    lo, hi = bt.ci95(rs)
    return {
        "verdict": v, "failed_rules": failed, "checks": checks,
        "n_trades": len(rs), "avg_r_net": real, "avg_r_gross": bt.mean([t["r_gross"] for t in trades]),
        "total_r_net": sum(rs), "win_rate": (sum(1 for r in rs if r > 0) / len(rs)) if rs else float("nan"),
        "ci95": [lo, hi], "ci_includes_zero": (lo <= 0 <= hi) if rs else None,
        "mde_30": bt.mde(rs, 30), "mde_n": bt.mde(rs, len(rs)) if rs else float("nan"),
        "random_pctl": pctl, "random_avg_mean": bt.mean(avgs) if avgs else float("nan"),
        "random_p90": sorted(avgs)[int(0.9 * len(avgs))] if avgs else float("nan"), "random_draws": len(avgs),
        "max_dd_r": dd, "top_ticker": top, "top_ticker_r": tot.get(top), "avg_r_wo_top": bt.mean(wo) if wo else float("nan"),
        "baseline_avg_r_net": bt.mean([t["r_baseline"] for t in trades]),
        "baseline_avg_r_gross": bt.mean([t["r_baseline_gross"] for t in trades]),
        "stress_avg_r_net": bt.mean([t["r_stress"] for t in trades]),
        "ambiguous": sum(1 for t in trades if t["ambiguous"]),
        "cap_binds": sum(1 for t in trades if t["cap_binds"]),
        "days_over_5": len(busy), "first5_n": len(first5), "first5_avg_r": bt.mean(first5) if first5 else float("nan"),
        "sessions": len(days), "sharpe_daily": bt.daily_sharpe(trades, days),
        "t_stat": bt.daily_sharpe(trades, days) * math.sqrt(len(days) / 252.0),
        "under_water_sessions": bt.longest_under_water(dr),
        "bh_sharpe_spy": bt.bh_sharpe(["SPY"], days), "bh_sharpe_gap_basket": bt.bh_sharpe(gap_syms, days),
        "n_tickers": len(gap_syms),
    }


# ----------------------------------------------------------------- RESULTS.md

def f(x, d=2, sign=True):
    if x is None or (isinstance(x, float) and x != x):
        return "n/a"
    return f"{x:+.{d}f}" if sign else f"{x:.{d}f}"


RULE_NAMES = {"1_min_trades": "1. At least 30 trades", "2_avg_r_net_positive": "2. Average R > 0 after costs",
              "3_beats_random_p90": "3. Beats random entries (≥ 90th percentile)",
              "4_max_dd_le_10R": "4. Max drawdown ≤ 10R", "5_not_one_ticker": "5. Not one ticker's result"}


def rules_table(s: dict) -> list:
    c = s["checks"]
    vals = {"1_min_trades": f"{c['1_min_trades']['value']} trades",
            "2_avg_r_net_positive": f"{f(c['2_avg_r_net_positive']['value'], 3)}R",
            "3_beats_random_p90": f"{f(c['3_beats_random_p90']['value'], 1, False)}th percentile "
                                  f"(random average {f(s['random_avg_mean'], 3)}R, 90th {f(s['random_p90'], 3)}R)",
            "4_max_dd_le_10R": f"{f(c['4_max_dd_le_10R']['value'], 2, False)}R",
            "5_not_one_ticker": f"{f(c['5_not_one_ticker']['value'], 3)}R without {s['top_ticker']} "
                                f"({f(s['top_ticker_r'], 2)}R)"}
    out = ["| Rule | Result | Pass |", "|---|---|---|"]
    for k, name in RULE_NAMES.items():
        out.append(f"| {name} | {vals[k]} | {'yes' if c[k]['pass'] else 'NO'} |")
    return out


def verdict_line(s: dict, window: str) -> str:
    lo, hi = s["ci95"]
    names = ", ".join(RULE_NAMES[k] for k in s["failed_rules"]) or "none"
    z = " The range includes zero, so this sample cannot tell the average from no edge." if s["ci_includes_zero"] else ""
    return (f"**{window} verdict: {s['verdict']}.** Failed rules: {names}. {s['n_trades']} trades, average "
            f"{f(s['avg_r_net'], 3)}R after costs; 95% confidence range {f(lo, 3)}R to {f(hi, 3)}R.{z}")


def reported_block(s: dict) -> list:
    lo, hi = s["ci95"]
    return [
        f"- Trades {s['n_trades']} on {s['n_tickers']} tickers; win rate {f(s['win_rate'] * 100 if s['n_trades'] else None, 1, False)}%.",
        f"- Average R after costs {f(s['avg_r_net'], 3)}R, before costs {f(s['avg_r_gross'], 3)}R; total {f(s['total_r_net'], 2)}R.",
        f"- 95% confidence range for average R: {f(lo, 3)}R to {f(hi, 3)}R"
        + (" (includes zero)." if s["ci_includes_zero"] else " (excludes zero)."),
        f"- Smallest average R that 30 trades could reliably detect (5% test, 80% power, this spread): "
        f"{f(s['mde_30'], 3, False)}R; with {s['n_trades']} trades: {f(s['mde_n'], 3, False)}R.",
        f"- Hold-to-15:51 baseline (same entry and stop, no partial, no break-even, no trail): "
        f"{f(s['baseline_avg_r_net'], 3)}R after costs ({f(s['baseline_avg_r_gross'], 3)}R before).",
        f"- Stress row, 0.10% slippage per side: {f(s['stress_avg_r_net'], 3)}R.",
        f"- Random-entry control: real average sits at the {f(s['random_pctl'], 1, False)}th percentile of "
        f"{s['random_draws']} draws (draw average {f(s['random_avg_mean'], 3)}R).",
        f"- Max drawdown {f(s['max_dd_r'], 2, False)}R (trades in exit order); longest time under water "
        f"{s['under_water_sessions']} sessions.",
        f"- Ambiguous bars (one bar reached both the stop and the 0.75R level; counted as a stop): {s['ambiguous']}.",
        f"- 10% position cap shrank real risk below 1%: {s['cap_binds']} of {s['n_trades']} trades.",
        f"- Days with more than 5 alerts: {s['days_over_5']}. First 5 a day only: {s['first5_n']} trades, "
        f"average {f(s['first5_avg_r'], 3)}R.",
        f"- Net Sharpe on daily P&L (1% risk per trade, flat days included, √252, risk-free 0): "
        f"{f(s['sharpe_daily'], 2)}; t ≈ Sharpe × √years = {f(s['t_stat'], 2)} over {s['sessions']} sessions.",
        f"- Buy-and-hold Sharpe, same sessions: SPY {f(s['bh_sharpe_spy'], 2)}; equal-weight basket of the "
        f"traded gap tickers {f(s['bh_sharpe_gap_basket'], 2)}.",
    ]


def funnel(s: dict) -> str:
    o = s["outcomes"]
    parts = ", ".join(f"{v} {k}" for k, v in sorted(o.items(), key=lambda x: -x[1]))
    return (f"{s['n_gap_days']} ticker-days with a daily open ≥ 3% above the prior close; {s['n_candidates']} made "
            f"the 09:25 list with full warm-up. Outcomes: {parts}.")


def write_results(build: dict, sealed: dict = None, probe: str = ""):
    today = dt.datetime.now(bt.ET).date()
    L = ["# Backtest results: Gap and Go (V0)", ""]
    if bt.DEV:
        L = [f"# {bt.DEV_HEADER}: V0 on the dev subset, build window only", "",
             f"Universe: {bt.dev_label()}. For building and debugging only: no rule changes come from these "
             "numbers, and the sealed window is never touched.", ""]
    if sealed is None:
        L += ["**Sealed window not yet opened.** This file holds the build verdict, written before the sealed "
              f"window ({bt.SEALED_START} on) is opened, per RULES.md §3.", "",
              verdict_line(build, "Build-window (information only, not the pass test)"), ""]
    else:
        L += [verdict_line(sealed, "Sealed-window"), "",
              f"Build window, for comparison (not a pass test): {build['verdict']}, {build['n_trades']} trades, "
              f"average {f(build['avg_r_net'], 3)}R after costs.", ""]
    L += ["## What was tested (plain mechanics)",
          "- **Who can trade:** today's list of US stocks worth $1B or more. A stock is on the morning list when, at "
          "09:25 ET, its last premarket trade is at least $3 and at least 3% above yesterday's close, and it has "
          "traded at least 20,000 shares since 04:00.",
          "- **When it buys:** every 5 minutes from 10:05 to 15:30 ET, on the last finished 5-minute bar. All six "
          "checks must hold: the price is above yesterday's high (D1); yesterday's close is above the 200-day "
          "average close (D2); today's 09:30 open is at least 3% above yesterday's close (D3); the price is above "
          "the premarket high (I1); the price is above today's high before this bar (I2); and volume so far today "
          "is at least twice the average for the same time of day over the last 14 sessions (I3). Only the first "
          "signal per stock per day counts. The buy is at the open of the next 5-minute bar.",
          "- **How it sells (swing-trail):** the stop starts 1% below the day's low. 1R is the distance "
          "from the buy to the stop. A third is sold when price reaches 0.75R above the buy, and the stop moves to "
          "1% below the buy. At 1R above the buy the stop moves to the buy price. After that the stop follows the "
          "5-minute swing lows up. Whatever is left is sold at 15:51.",
          "- **Costs:** 0.05% slippage on each buy and each stop or time sale; the 0.75R sale is a resting limit "
          "and doesn't slip; no commission.",
          "- **R** is profit or loss divided by 1R. +1R means the trade made what it risked.",
          f"- **Windows:** build {bt.BUILD[0]} to {bt.BUILD[1]}; sealed {bt.SEALED_START} to the last full trading day. The "
          "pass rules are tested on the sealed window only.", ""]
    if sealed is not None:
        L += [f"## Pass rules on the sealed window ({sealed['start']} to {sealed['end']})", ""] + rules_table(sealed) + [""]
        L += ["### Also reported, sealed window"] + reported_block(sealed) + ["", funnel(sealed), ""]
    L += [f"## Build window ({build['start']} to {build['end']})", "",
          "The same five rules, applied to build data for information only:", ""] + rules_table(build) + [""]
    L += ["### Also reported, build window"] + reported_block(build) + ["", funnel(build), ""]
    L += ["## Variant ledger (RULES.md §7)",
          "V0 is the spec above. The 128-cell five-minute grid (amendments A1, A2) is the variant ledger; its full "
          "table, the number of variants tried and the effective number are in `GRID_RESULTS.md`. No variant can "
          "replace V0 on the sealed window. The baseline and the stress row are not variants.", "",
          "| ID | Settings | Date | Build | Sealed |", "|---|---|---|---|---|",
          f"| V0 | 5-min, swing-trail exits, flat 15:51, gap ≥ 3%, 200-day SMA, RVOL ≥ 2×, no resistance check | "
          f"{today} | {build['n_trades']} trades, {f(build['avg_r_net'], 3)}R | "
          + (f"{sealed['n_trades']} trades, {f(sealed['avg_r_net'], 3)}R |" if sealed else "not opened |"),
          "| G001–G128 | five-minute grid, see GRID_RESULTS.md | - | see GRID_RESULTS.md | finalists only |",
          "| 10/15-min cells, native 10/15-min run | tabled, not run (A2) | - | - | - |", ""]
    L += ["## The benchmark",
          "The random-entry control is the benchmark: the same stocks on the same days, entered at a random "
          "5-minute bar in the same window with the same stop rule, exits and costs. An index can't stand in for "
          "same-day entry timing. Buy-and-hold Sharpe ratios are shown as context only.", ""]
    L += ["## Caveats",
          "- **Survivorship:** the stock list is today's ≥ $1B list. Stocks that fell below $1B or were delisted "
          "since the window started are missing, which probably flatters the result.",
          "- **Short window:** five-minute history reaches back months, not years, so the result covers one market "
          "mood only.",
          "- **Daily open as the pre-screen:** gap days were found from Schwab daily bars (daily open ≥ 3% above "
          "the prior close) before any 5-minute bar was pulled. D3 itself uses the first regular-hours 5-minute "
          "bar's open.",
          "- **Warm-up drops:** Schwab keeps about 40,000 five-minute candles per stock, so busy names have the "
          "shortest history. Gap days without 14 earlier sessions of 5-minute bars are dropped, which thins the "
          "first weeks.",
          f"- **Earnings:** {probe or 'see GRID_RESULTS.md'}",
          "- **10- and 15-minute bars:** tabled, not run (A2).", ""]
    (bt.OUT / "DEV_RESULTS.md" if bt.DEV else bt.HERE / "RESULTS.md").write_text("\n".join(L))


def main():
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--build-only", action="store_true")
    g.add_argument("--final", action="store_true")
    ap.add_argument("--universe", choices=["full", "dev"], default="full",
                    help="dev = top-100 NASDAQ names by cap plus momentum mid-caps, build window only, out/dev/")
    a = ap.parse_args()
    if a.universe == "dev":
        if a.final:
            raise SystemExit("--universe dev runs the build window only: use --build-only")
        bt.use_dev()
    import json
    probe = json.loads((bt.DATA / "earnings_probe.json").read_text())["verdict"]
    build = run_window(*bt.BUILD, "build")
    print(verdict_line(build, "Build"))
    if a.build_only:
        if bt.DEV:
            write_results(build, None, probe)
        return
    write_results(build, None, probe)
    print("RESULTS.md written with the build verdict; opening the sealed window")
    end = bt.sealed_end()
    bt.open_sealed("V0", f"sealed {bt.SEALED_START}..{end}, after build verdict {build['verdict']} written to RESULTS.md")
    sealed = run_window(bt.SEALED_START, end, "sealed")
    write_results(build, sealed, probe)
    print(verdict_line(sealed, "Sealed"))


if __name__ == "__main__":
    main()
