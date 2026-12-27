"""Open-window premarket-high break diagnostic (RULES.md amendment A6). Build window only; never opens sealed.

  python3 backtest/open_window.py      # 8 cells on the build window -> out/open_window/ + OPEN_WINDOW_RESULTS.md

Entry P: the first regular-hours 5-minute bar ending 09:35, 09:40 or 09:45 whose close is above the
premarket high (04:00-09:30); buy at the next bar's open. Control entry O: buy at the 09:35 open on the
same days, no premarket-high condition. Day filter: none (the 09:25 list only) or 52w (the 09:30 open
is above the highest daily high of the prior 252 sessions). Stop: signal-bar low x 0.99. Exits VW
(5-minute close below VWAP) or E (hard stop only), flat at 15:51. Cells P01-P04, O01-O04.

Reuses bt (list, data, stats helpers) and run_grid.Sim / run_grid.stats unchanged. No random control:
the frozen rule-3 control draws 10:05-15:30, which doesn't fit an open entry; O is the control.
"""
from __future__ import annotations

import datetime as dt
import itertools
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import bt                                    # noqa: E402
import run_grid as G                         # noqa: E402
import gap_and_go                                   # noqa: E402

OUT = bt.OUT / "open_window"
REPORT = HERE / "OPEN_WINDOW_RESULTS.md"
SIGNAL_ENDS = (dt.time(9, 35), dt.time(9, 40), dt.time(9, 45))   # A6: bars ending in the first 15 minutes
HIGH_SESSIONS = 252                                              # A6: 52-week high = prior 252 sessions
GRID_META = bt.OUT / "grid_build_meta.json"                      # the grid's build run: must have the same 09:25 list


def cells() -> list:
    out = []
    for entry, prefix in (("P", "P"), ("O", "O")):
        for k, (flt, ex) in enumerate(itertools.product(("none", "52w"), ("VW", "E")), 1):
            out.append({"id": f"{prefix}{k:02d}", "family": "W", "entry": entry, "filter": flt, "exit": ex,
                        "hold": "flat"})
    return out


def label(c):
    e = "PM-high break" if c["entry"] == "P" else "buy 09:35 open"
    f = "list only" if c["filter"] == "none" else "open above 52-week high"
    return f"{e}, {f}, exit {c['exit']}"


def p_signal(rth, pmh):
    """First bar ending 09:35/09:40/09:45 that closes above the premarket high, else None."""
    if pmh is None:
        return None
    for ts, row in rth.iterrows():
        end = (ts + gap_and_go.BAR).time()
        if end > SIGNAL_ENDS[-1]:
            break
        if end in SIGNAL_ENDS and float(row["close"]) > pmh:
            return ts
    return None


def o_signal(rth):
    """The 09:30 bar (entry at the 09:35 open), or None when the session has no 09:30 bar."""
    if rth.empty or rth.index[0].time() != dt.time(9, 30):
        return None
    return rth.index[0]


def above_52w(daily, day, open_px):
    """True/False when 252 prior sessions exist, else None (not eligible)."""
    p = gap_and_go.prior_daily(daily, day)
    if len(p) < HIGH_SESSIONS:
        return None
    return bool(open_px > float(p["high"].iloc[-HIGH_SESSIONS:].max()))


def ev_for(rth, sig_ts, pmh):
    low = float(rth.loc[sig_ts, "low"])
    return {"signal_bar": sig_ts.isoformat(), "stop": low * 0.99, "signal_low": low,
            "lod": float(rth.loc[:sig_ts, "low"].min()), "pmh": pmh}


def scan(cands):
    """{cand.key: {(entry, filter): ev}}."""
    out, n52 = {}, {"eligible": 0, "above": 0}
    for c in cands:
        rth = bt.day_rth(c)
        if rth.empty:
            out[c.key] = {}
            continue
        pmh = gap_and_go.premarket_high(c.bars, c.day)
        a52 = above_52w(c.daily, c.day, float(rth["open"].iloc[0])) if rth.index[0].time() == dt.time(9, 30) else None
        if a52 is not None:
            n52["eligible"] += 1
            n52["above"] += int(a52)
        found = {}
        for entry, sig in (("P", p_signal(rth, pmh)), ("O", o_signal(rth))):
            if sig is None:
                continue
            ev = ev_for(rth, sig, pmh)
            found[(entry, "none")] = ev
            if a52:
                found[(entry, "52w")] = ev
        out[c.key] = found
    return out, n52


def run(cands, sig, days, basket, spy):
    by_key = {c.key: c for c in cands}
    sim = G.Sim()
    res = {}
    for cell in cells():
        trades = []
        for key, found in sig.items():
            ev = found.get((cell["entry"], cell["filter"]))
            if ev is None:
                continue
            c = by_key[key]
            mark = (dt.datetime.fromisoformat(ev["signal_bar"]) + gap_and_go.BAR)
            t = sim.trade(c, ev, mark, cell["exit"], cell["hold"], "W")
            if t["status"] == "ok":
                trades.append(t)
        res[cell["id"]] = G.stats(cell, trades, [], days, 0, basket, spy)
    return res


def by_signal_bar(res, p_id):
    """A P cell's trades split by the bar that fired (bar end 09:35 / 09:40 / 09:45)."""
    out = {}
    for t in res[p_id]["trades"]:
        h, m = map(int, t["signal_bar"].split(":"))
        end = f"{h:02d}:{m + 5:02d}"
        out.setdefault(end, []).append(t["r_net"])
    return {k: {"n": len(v), "avg": bt.mean(v)} for k, v in sorted(out.items())}


def fmt(x, spec="+.3f"):
    return "n/a" if x is None or x != x else format(x, spec)


def write_report(res, meta, splits):
    L = ["# Open-window premarket-high break (amendment A6, diagnostic)", "",
         f"Build window {meta['start']} to {meta['end']} ({meta['sessions']} sessions, {meta['candidates']} candidate "
         f"ticker-days on the 09:25 list). Sealed window not opened. Generated by `backtest/open_window.py`; numbers in "
         f"`out/open_window/`. Rule: `RULES.md` A6.", "",
         "**Diagnostic only.** This window is shared with V0, the grid, A3 and A5, so nothing here can pass. It is a "
         "direction check before the same rule gets its real test on other data (A7).", "",
         f"52-week-high filter: {meta['n52']['eligible']} ticker-days had 252 prior sessions; "
         f"{meta['n52']['above']} opened above their 52-week high.", "",
         "| Cell | Rule | Trades | Avg R | Win | Sharpe | t | Max DD (R) | Top ticker | Avg R without it |",
         "|---|---|---:|---:|---:|---:|---:|---:|---|---:|"]
    for k, v in res.items():
        L.append(f"| {k} | {label(v['cell'])} | {v['n']} | {fmt(v['avg_r'])} | {fmt(v['win_rate'], '.0%')} | "
                 f"{fmt(v['sharpe'], '+.2f')} | {fmt(v['t'], '+.2f')} | {fmt(v['max_dd'], '.1f')} | "
                 f"{v['top_ticker']} | {fmt(v['avg_r_wo_top'])} |")
    L += ["", "## Does the premarket-high break add anything over buying the open?", "",
          "Compare each P cell with its O cell over all of its own days (P01 vs O01, and so on), in the table above. "
          "A same-days comparison would be unfair: a P day is chosen because price broke the premarket high by "
          "09:45, after O's 09:35 entry, so O would be credited with a rise the selection already saw.", "",
          "P trades by the bar that fired (bar end):", "",
          "| P cell | 09:35 n / avg R | 09:40 n / avg R | 09:45 n / avg R |", "|---|---|---|---|"]
    for k, s in splits.items():
        cells_ = [f"{s[e]['n']} / {fmt(s[e]['avg'])}" if e in s else "0" for e in ("09:35", "09:40", "09:45")]
        L.append(f"| {k} | " + " | ".join(cells_) + " |")
    L += ["", "## Notes", "",
          "- Stop = signal-bar low × 0.99 (A3 convention). The E exit (hard stop only) shows what the VWAP "
          "exit adds.",
          "- 5-minute bars are coarse for an entry within minutes of the open; the first possible fill is 09:35.",
          "- Price only: no catalyst filter.",
          "- Survivorship: today's ≥$1B list applied to past dates flatters longs, as in every cell.", ""]
    REPORT.write_text("\n".join(L))


def main():
    start, end = bt.BUILD
    assert end < bt.SEALED_START
    log_rows = []
    cands = bt.build_candidates(start, end, log_rows)
    print(f"{len(cands)} candidates", flush=True)
    if GRID_META.exists():
        want = json.loads(GRID_META.read_text())["candidates"]
        if len(cands) != want:
            raise SystemExit(f"candidate gate FAILED: {len(cands)} != {want} (the 09:25 list changed since run_grid.py)")
    sig, n52 = scan(cands)
    days = bt.sessions(start, end)
    basket = bt.bh_sharpe(sorted({c.sym for c in cands}), days)
    spy = bt.bh_sharpe(["SPY"], days)
    res = run(cands, sig, days, basket, spy)
    splits = {f"P{k:02d}": by_signal_bar(res, f"P{k:02d}") for k in range(1, 5)}
    meta = {"start": start.isoformat(), "end": end.isoformat(), "candidates": len(cands), "sessions": len(days),
            "n52": n52, "sealed_opened": False, "bh_spy": spy, "bh_basket": basket}
    rows = [{"id": k, **{x: v["cell"][x] for x in ("entry", "filter", "exit", "hold")},
             **{x: v.get(x) for x in ("n", "avg_r", "avg_r_gross", "total_r", "win_rate", "sharpe", "t", "max_dd",
                                      "under_water", "top_ticker", "avg_r_wo_top", "ambiguous")}}
            for k, v in res.items()]
    bt.write_csv(OUT / "cells.csv", rows)
    bt.write_csv(OUT / "trades.csv", [dict(t, cell=k) for k, v in res.items() for t in v["trades"]])
    bt.write_json(OUT / "meta.json", dict(meta, splits=splits))
    write_report(res, meta, splits)
    for k, v in res.items():
        print(f"{k} {label(v['cell'])}: n {v['n']} avg {fmt(v['avg_r'])} win {fmt(v['win_rate'], '.0%')}")
    print(f"report: {REPORT}")


if __name__ == "__main__":
    main()
