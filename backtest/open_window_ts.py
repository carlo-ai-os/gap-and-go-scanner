"""A6 open-window cells on TradeStation history (RULES.md amendment A7, the real test).

  python3 backtest/open_window_ts.py --build     # 2024 only: 8 cells, finalists -> out/open_window_ts/build_*
  python3 backtest/open_window_ts.py --sealed    # opens 2025 once (logged A7_TS), scores finalists + O cells

Data: backtest/data/tradestation/bt_data, or $TS_STORE/bt_data (from backtest/ts_prep.py). bt.DATA is pointed there; the
09:25 list, cells, stops, exits and costs are open_window.py (A6) unchanged. Premarket on TradeStation starts
06:00 ET, so the premarket high and volume are 06:00-09:30 here (A7).
Finalists (2024): P cells with >= 30 trades, net avg R > 0, deflated Sharpe prob >= 0.90 at N = 8, median
one-step neighbour (entry, filter or exit changed) avg R > 0, and net R >= 2 x max drawdown.
Pass (2025): >= 30 trades; avg R > 0; avg R without the top ticker > 0; avg R above the matching O cell;
net R >= 2 x max drawdown.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import statistics
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import bt                                    # noqa: E402
import open_window as OW                     # noqa: E402
import run_grid as G                         # noqa: E402
import ts_prep                               # noqa: E402

bt.DATA = ts_prep.DST
bt.OUT = HERE / "out" / "open_window_ts"     # bt.SEALED_LOG stays out/sealed_open.log
REPORT = HERE / "OPEN_WINDOW_TS_RESULTS.md"
BUILD = (dt.date(2024, 1, 2), dt.date(2024, 12, 31))
SEALED = (dt.date(2025, 1, 2), dt.date(2025, 12, 31))
DROP = {}                                    # {symbol: reason} for names whose bars are clearly wrong (see A7 gate b)
N_CELLS = 8
DD_MULT = 2.0
KIND = "A7_TS"


def candidates(start, end):
    log_rows = []
    cands = bt.build_candidates(start, end, log_rows)
    dropped = [c for c in cands if c.sym in DROP]
    cands = [c for c in cands if c.sym not in DROP]
    return cands, log_rows, len(dropped)


def score(start, end):
    cands, log_rows, n_drop = candidates(start, end)
    sig, n52 = OW.scan(cands)
    days = bt.sessions(start, end)
    basket = bt.bh_sharpe(sorted({c.sym for c in cands}), days)
    spy = bt.bh_sharpe(["SPY"], days)
    res = OW.run(cands, sig, days, basket, spy)
    meta = {"start": start.isoformat(), "end": end.isoformat(), "candidates": len(cands), "sessions": len(days),
            "dropped_cands": n_drop, "n52": n52, "bh_spy": spy, "bh_basket": basket,
            "symbols": len({c.sym for c in cands})}
    return res, meta


def neighbours(cell, res):
    out = []
    for part, opts in (("entry", ("P", "O")), ("filter", ("none", "52w")), ("exit", ("VW", "E"))):
        for o in opts:
            if o != cell[part]:
                want = dict(cell, **{part: o})
                out += [k for k, v in res.items() if all(v["cell"][x] == want[x] for x in ("entry", "filter", "exit"))]
    return out


def dd_ok(v):
    return v["n"] > 0 and v["total_r"] >= DD_MULT * v["max_dd"]


def select(res):
    srs = [v["sr_daily"] for v in res.values() if v["sr_daily"] == v["sr_daily"]]
    var_sr = statistics.pvariance(srs) if len(srs) > 1 else 0.0
    sr0 = math.sqrt(var_sr) * G.exp_max_z(N_CELLS)
    for k, v in res.items():
        v["dsr"] = G.deflated_sharpe(v, sr0)
        nb = [res[x]["avg_r"] for x in neighbours(v["cell"], res)]
        nb = [x for x in nb if x == x]
        v["nb_median"] = statistics.median(nb) if nb else float("nan")
        v["dd_ok"] = dd_ok(v)
        v["eligible"] = bool(v["cell"]["entry"] == "P" and v["n"] >= G.MIN_BUILD_TRADES and v["avg_r"] > 0
                             and v["dsr"] == v["dsr"] and v["dsr"] >= G.DSR_MIN
                             and v["nb_median"] == v["nb_median"] and v["nb_median"] > 0 and v["dd_ok"])
    fin = sorted([k for k, v in res.items() if v["eligible"]], key=lambda k: -res[k]["dsr"])
    return fin, {"sr0_annual": sr0 * math.sqrt(252), "var_sr_daily": var_sr, "N": N_CELLS}


def match_o(pid):
    return "O" + pid[1:]


def passes(v, o):
    checks = {"trades>=30": v["n"] >= 30, "avg_r>0": v["avg_r"] > 0,
              "wo_top>0": v["avg_r_wo_top"] == v["avg_r_wo_top"] and v["avg_r_wo_top"] > 0,
              "beats_O": o["n"] > 0 and v["avg_r"] > o["avg_r"], "net>=2xDD": dd_ok(v)}
    return all(checks.values()), checks


def rows(res):
    keep = ("n", "avg_r", "avg_r_gross", "total_r", "win_rate", "sharpe", "t", "max_dd", "under_water", "top_ticker",
            "avg_r_wo_top", "ambiguous", "dsr", "nb_median", "dd_ok", "eligible")
    return [{"id": k, **{x: v["cell"][x] for x in ("entry", "filter", "exit")}, **{x: v.get(x) for x in keep}}
            for k, v in res.items()]


def dump(tag, res, meta):
    bt.write_csv(bt.OUT / f"{tag}_cells.csv", rows(res))
    bt.write_csv(bt.OUT / f"{tag}_trades.csv", [dict(t, cell=k) for k, v in res.items() for t in v["trades"]])
    bt.write_json(bt.OUT / f"{tag}_meta.json", meta)


def table(res, extra=None):
    f = OW.fmt
    L = ["| Cell | Rule | Trades | Avg R | Win | Net R | Max DD | Net/DD | Sharpe | Top ticker | Avg R w/o it |"
         + (" " + extra[0] + " |" if extra else ""),
         "|---|---|---:|---:|---:|---:|---:|---:|---:|---|---:|" + ("---|" if extra else "")]
    for k, v in res.items():
        ratio = v["total_r"] / v["max_dd"] if v["max_dd"] else float("nan")
        L.append(f"| {k} | {OW.label(v['cell'])} | {v['n']} | {f(v['avg_r'])} | {f(v['win_rate'], '.0%')} | "
                 f"{f(v['total_r'], '+.1f')} | {f(v['max_dd'], '.1f')} | {f(ratio, '.2f')} | "
                 f"{f(v['sharpe'], '+.2f')} | {v['top_ticker']} | {f(v['avg_r_wo_top'])} |"
                 + (f" {extra[1](k, v)} |" if extra else ""))
    return L


def build():
    res, meta = score(*BUILD)
    fin, luck = select(res)
    meta.update(finalists=fin, luck=luck, splits={p: OW.by_signal_bar(res, p) for p in ("P01", "P02", "P03", "P04")})
    dump("build", res, meta)
    f = OW.fmt
    L = ["# Open-window premarket-high break on TradeStation history (amendment A7)", "",
         "Rule: `RULES.md` A6 (cells) and A7 (windows, finalists, pass rules). Generated by "
         "`backtest/open_window_ts.py`; numbers in `out/open_window_ts/`.", "",
         f"## Build window {BUILD[0]} to {BUILD[1]} ({meta['sessions']} sessions, {meta['candidates']} candidate ticker-days, "
         f"{meta['symbols']} names)", "",
         f"52-week filter: {meta['n52']['eligible']} ticker-days eligible, {meta['n52']['above']} opened above. "
         f"Deflated Sharpe at N = {N_CELLS}; null Sharpe (annual) {luck['sr0_annual']:.2f}.", ""]
    L += table(res, ("DSR / nb median / eligible",
                     lambda k, v: f"{f(v['dsr'], '.2f')} / {f(v['nb_median'])} / {'yes' if v['eligible'] else 'no'}"))
    L += ["", f"**Finalists:** {', '.join(fin) if fin else 'none'}.", ""]
    REPORT.write_text("\n".join(L) + "\n")
    print("\n".join(L))
    return 0


def sealed():
    bm = json.loads((bt.OUT / "build_meta.json").read_text())
    fin = bm["finalists"]
    if not fin:
        raise SystemExit("no finalists on the build window: nothing to score; the sealed window stays shut")
    bt.open_sealed(KIND, f"sealed {SEALED[0]}..{SEALED[1]}, finalists {','.join(fin)} (TradeStation data, RULES A7)")
    res, meta = score(*SEALED)
    verdict = {}
    for p in fin:
        ok, checks = passes(res[p], res[match_o(p)])
        verdict[p] = {"pass": ok, "checks": checks}
    meta.update(finalists=fin, verdict=verdict,
                splits={p: OW.by_signal_bar(res, p) for p in fin})
    dump("sealed", res, meta)
    f = OW.fmt
    L = ["", f"## Sealed window {SEALED[0]} to {SEALED[1]} (opened once; {meta['sessions']} sessions, {meta['candidates']} candidates)", ""]
    L += table(res)
    L += ["", "| Finalist | Pass | " + " | ".join(next(iter(verdict.values()))["checks"]) + " |",
          "|---|---|" + "---|" * len(next(iter(verdict.values()))["checks"])]
    for p, v in verdict.items():
        L.append(f"| {p} | {'PASS' if v['pass'] else 'FAIL'} | " + " | ".join("yes" if x else "no" for x in v["checks"].values()) + " |")
    L += ["", ""]
    with open(REPORT, "a") as fh:
        fh.write("\n".join(L))
    print("\n".join(L))
    return 0


def main():
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--build", action="store_true")
    g.add_argument("--sealed", action="store_true")
    a = ap.parse_args()
    return build() if a.build else sealed()


if __name__ == "__main__":
    sys.exit(main())
