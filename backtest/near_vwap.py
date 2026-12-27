"""Near-VWAP pullback diagnostic (RULES.md amendment A5). Build window only; never opens sealed.

  python3 backtest/near_vwap.py      # 36 cells on the build window -> out/near_vwap/ + NEAR_VWAP_RESULTS.md

Run `run_grid.py --build-only` first: this script checks itself against its output.

Cells: the A3 touch cells W01-W12 (near 0, the control, rerun) and N01-N24 = tolerance p in
{0.2, 0.5}% x daily filter x exit (VW/R/E) x hold. Near entry: previous bar closed above VWAP,
signal-bar low <= VWAP x (1 + p/100), close above VWAP (gap_and_go.vwap_pullback(near_pct=p)).
Everything else is A3. run_grid / bt are reused unedited: this script swaps run_grid.scan,
run_grid.entry_key and run_grid.neighbors for its own versions at run time, so run_grid.window,
run_cells, stats, cluster_count, deflated_sharpe and select run as they are.

Reproduction gate: W01-W12 must equal out/grid_build_cells.csv (n, avg_r, win_rate exactly) or
the script exits 1 before writing the report.
"""
from __future__ import annotations

import csv
import itertools
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import bt                                    # noqa: E402
import run_grid as G                         # noqa: E402
import gap_and_go                                   # noqa: E402

NEARS = (0.2, 0.5)                           # A5 tolerances, % above VWAP
OUT = bt.OUT / "near_vwap"
REPORT = HERE / "NEAR_VWAP_RESULTS.md"
GRID_CELLS = bt.OUT / "grid_build_cells.csv"


# ----------------------------------------------------------------- cells

def cells() -> list:
    out = [dict(c, near=0.0) for c in G.cells() if c["family"] == "W"]          # W01-W12, as run_grid builds them
    for k, (p, df, e, h) in enumerate(itertools.product(NEARS, G.W_FILTERS, G.W_EXITS, G.HOLDS), 1):
        out.append({"id": f"N{k:02d}", "family": "W", "exit": e, "hold": h, "filter": df, "near": p})
    return out


def entry_key(c):
    return ("W", c["filter"], c["near"])


def settings(c):
    return (c["near"], c["filter"], c["exit"], c["hold"])


def twin(c, by_settings):
    return by_settings[(0.0, c["filter"], c["exit"], c["hold"])]


def label(c):
    band = "touch" if c["near"] == 0 else f"near {c['near']:g}%"
    return f"{band} {c['exit']} {c['hold']} {'prior high' if c['filter'] == 'prior_high' else '60-session high'}"


def make_neighbors(cell_list):
    """run_grid.neighbors keys W cells by (filter, exit, hold), which would collide across
    tolerances. Same rule (change one setting at a time), with tolerance as one more setting."""
    ids = {settings(c): c["id"] for c in cell_list}
    nears = tuple(sorted({c["near"] for c in cell_list}))

    def neighbors(cell, _by_settings=None):
        out = []
        for part, opts in (("near", nears), ("filter", G.W_FILTERS), ("exit", G.W_EXITS), ("hold", G.HOLDS)):
            for o in opts:
                if o != cell[part]:
                    out.append(ids[settings(dict(cell, **{part: o}))])
        return out
    return neighbors


# ----------------------------------------------------------------- signals

def scan(cands: list, cell_list=None) -> dict:
    """The W branch of run_grid.scan, once per tolerance: {cand.key: {("W", filter, near): (mark, ev)}}."""
    cl = cell_list or cells()
    wks = sorted({entry_key(c) for c in cl})
    nears = sorted({wk[2] for wk in wks})
    out = {}
    for c in cands:
        t200 = gap_and_go.d2_prior_close_above_sma(c.daily, c.day, bt.WARMUP_DAILY)[0]
        found = {}
        if t200:                              # A3: SMA200 is required in every W cell
            for p in nears:
                todo = [wk for wk in wks if wk[2] == p]
                for m in bt.marks(c.day, c.close):
                    ev = gap_and_go.evaluate_vwap(c.daily, c.bars, c.day, m, c.close,
                                           resistance_sessions=bt.RES_SESSIONS, near_pct=p)
                    for wk in todo:
                        if wk not in found and gap_and_go.vwap_variant_pass(ev, wk[1]):
                            found[wk] = (m, ev)
                    if all(wk in found for wk in todo):
                        break
        out[c.key] = found
    return out


# ----------------------------------------------------------------- gate and split

def reproduce(res) -> tuple:
    """W01-W12 vs the grid build file: n, avg_r and win_rate must be equal exactly."""
    with open(GRID_CELLS, newline="") as f:
        ref = {r["id"]: r for r in csv.DictReader(f) if r["id"].startswith("W")}
    lines, ok = [], len(ref) == 12
    for k in sorted(ref):
        v, r = res[k], ref[k]
        same = (v["n"] == int(r["n"]) and v["avg_r"] == float(r["avg_r"]) and v["win_rate"] == float(r["win_rate"]))
        ok = ok and same
        lines.append(f"{k}: n {v['n']} vs {r['n']}, avg_r {v['avg_r']!r} vs {r['avg_r']}, "
                     f"win {v['win_rate']!r} vs {r['win_rate']} -> {'same' if same else 'DIFFERENT'}")
    return ok, lines


def split(near_trades: list, touch_trades: list) -> dict:
    """Sort a near cell's trades against its touch twin's. Keys are (date, symbol): one trade per
    stock per day. same = same day and signal bar; earlier = the touch cell traded that day but
    later; new_day = the touch cell never traded that day. later/touch_only must be 0 (the touch
    rule implies the near rule, so a near cell always fires at or before its twin)."""
    tw = {(t["date"], t["symbol"]): t for t in touch_trades}
    nk = {(t["date"], t["symbol"]) for t in near_trades}
    g = {"same": [], "earlier": [], "new_day": [], "later": []}
    twin_on_earlier = []
    for t in near_trades:
        k = (t["date"], t["symbol"])
        if k not in tw:
            g["new_day"].append(t["r_net"])
        elif t["signal_bar"] == tw[k]["signal_bar"]:
            g["same"].append(t["r_net"])
        elif t["signal_bar"] < tw[k]["signal_bar"]:
            g["earlier"].append(t["r_net"])
            twin_on_earlier.append(tw[k]["r_net"])
        else:
            g["later"].append(t["r_net"])
    touch_only = [t["r_net"] for k, t in tw.items() if k not in nk]
    row = {}
    for name, rs in list(g.items()) + [("touch_only", touch_only), ("twin_on_earlier", twin_on_earlier)]:
        row[f"{name}_n"] = len(rs)
        row[f"{name}_avg_r"] = bt.mean(rs) if rs else float("nan")
        row[f"{name}_total_r"] = sum(rs)
    return row


# ----------------------------------------------------------------- outputs

def fmt(x, spec="+.3f"):
    return "n/a" if x is None or x != x else format(x, spec)


def dump(res, meta, splits):
    rows = []
    for k, v in res.items():
        c = v["cell"]
        rows.append({"id": k, "near_pct": c["near"], "filter": c["filter"], "exit": c["exit"], "hold": c["hold"],
                     **{x: v.get(x) for x in ("n", "avg_r", "avg_r_gross", "total_r", "win_rate", "sharpe", "t",
                                              "max_dd", "under_water", "random_pctl", "random_avg", "ambiguous",
                                              "held", "overnight_unavailable", "top_ticker", "avg_r_wo_top",
                                              "dsr", "dsr_nall", "nb_median", "cluster", "eligible",
                                              "bh_spy", "bh_basket")},
                     **splits.get(k, {})})
    bt.write_csv(OUT / "cells.csv", rows)
    bt.write_csv(OUT / "trades.csv", [dict(t, cell=k, near_pct=v["cell"]["near"])
                                      for k, v in res.items() for t in v["trades"]])
    bt.write_json(OUT / "meta.json", meta)


def write_report(res, meta, splits, repro_lines):
    by = {settings(v["cell"]): k for k, v in res.items()}
    luck = meta["luck"]
    L = ["# Near-VWAP pullback test (amendment A5, diagnostic)", "",
         f"Build window {meta['start']} to {meta['end']} ({meta['sessions']} sessions, {meta['candidates']} candidate "
         f"ticker-days). Sealed window not opened. Generated by `backtest/near_vwap.py`; numbers in "
         f"`out/near_vwap/`.", "",
         "**What changed:** the A3 entry needs the signal bar's low to touch VWAP. The near rule lets the low sit up "
         "to p% above VWAP (low ≤ VWAP × (1 + p/100)); the bar must still close above VWAP and the previous bar "
         "must still have closed above VWAP. p = 0 is the touch rule. Everything else (list, SMA200, daily filter, "
         "stop = signal-bar low × 0.99, exits, holds, costs, one trade per stock per day) is A3.", "",
         "**Data-prompted:** A5 follows from A3 and A4 results already seen. It changes no verdict.", "",
         "## Reproduction gate", "",
         f"W01–W12 rerun here {'REPRODUCE' if meta['reproduced'] else 'DO NOT REPRODUCE'} "
         f"`out/grid_build_cells.csv` exactly (trade count, avg R, win rate):", "", "```", *repro_lines, "```", "",
         "## Touch vs near, cell by cell", "",
         "Random pctl is the frozen rule-3 control (random bars on the days the cell fired). That control "
         "can flatter random entries (RULES.md A4), so treat it as a rough guide only.", "",
         "| Filter | Exit | Hold | Rule | Cell | Trades | Avg R | Win | Sharpe | t | Max DD (R) | Random pctl |",
         "|---|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|"]
    for df, e, h in itertools.product(G.W_FILTERS, G.W_EXITS, G.HOLDS):
        for p in (0.0,) + NEARS:
            k = by[(p, df, e, h)]
            v = res[k]
            L.append(f"| {'prior high' if df == 'prior_high' else '60-session high'} | {e} | {h} | "
                     f"{'touch' if p == 0 else f'near {p:g}%'} | {k} | {v['n']} | {fmt(v['avg_r'])} | "
                     f"{fmt(v['win_rate'], '.0%')} | {fmt(v['sharpe'], '+.2f')} | {fmt(v['t'], '+.2f')} | "
                     f"{fmt(v['max_dd'], '.1f')} | {fmt(v['random_pctl'], '.1f')} |")
    L += ["", "## Where the extra near trades come from", "",
          "Each near cell against its touch twin (same filter, exit, hold). **Same** = same day and signal bar. "
          "**Earlier** = a day the touch cell also traded, but the near rule fired on an earlier bar (the twin's "
          "avg R on those same days is shown for comparison). **New day** = a day the touch cell never traded.", "",
          "| Near cell | Twin | Same n | Same avg R | Earlier n | Earlier avg R | Twin on those days | "
          "New-day n | New-day avg R |",
          "|---|---|---:|---:|---:|---:|---:|---:|---:|"]
    for k, s in splits.items():
        L.append(f"| {k} ({label(res[k]['cell'])}) | {s['twin']} | {s['same_n']} | {fmt(s['same_avg_r'])} | "
                 f"{s['earlier_n']} | {fmt(s['earlier_avg_r'])} | {fmt(s['twin_on_earlier_avg_r'])} | "
                 f"{s['new_day_n']} | {fmt(s['new_day_avg_r'])} |")
    bad = [k for k, s in splits.items() if s["later_n"] or s["touch_only_n"]]
    L += ["", f"Sanity: near trades firing later than the twin, or twin trades missing from the near cell: "
              f"{'none' if not bad else 'FOUND in ' + ', '.join(bad)}.", ""]
    L += ["## Luck bar across the 36 cells", "",
          f"- Effective N {luck['n_eff']} (participation ratio {luck['participation_ratio']:.1f}); N = {luck['n_all']}.",
          f"- Best Sharpe expected from luck alone: {luck['null_luck_eff_annual']:.2f} at effective N, "
          f"{luck['null_luck_nall_annual']:.2f} at N = {luck['n_all']} (annualised).",
          f"- Cells meeting the A1 finalist rule (n ≥ 30, avg R > 0, deflated Sharpe ≥ 0.90, neighbour median > 0): "
          f"{', '.join(meta['eligible']) or 'none'}.",
          "- This pool (36 cells) is smaller than the full grid's 140, so its bar is lower, which makes this check "
          "lenient, not strict.", ""]
    L += ["## Notes", "",
          "- The overnight hold never runs past the window end (`bt.py` caps the next session at the window's "
          "last day), so an overnight trade taken on that day closes at 15:51, exactly as in the grid (W01–W12). "
          "No sealed data is read.",
          "- One trade per stock per day: a near cell's trade is its first qualifying bar, so on some days it "
          "replaces the touch trade with an earlier entry rather than adding a trade.", ""]
    L += ["## Verdict", "", meta["verdict"], ""]
    REPORT.write_text("\n".join(L))


def verdict(res, splits, eligible_n) -> str:
    """Plain-English summary built from the numbers."""
    def avg(ids, key):
        xs = [res[k][key] for k in ids if res[k][key] == res[k][key]]
        return sum(xs) / len(xs) if xs else float("nan")
    by_p = {p: [k for k, v in res.items() if v["cell"]["near"] == p] for p in (0.0,) + NEARS}
    parts = []
    for p in (0.0,) + NEARS:
        ids = by_p[p]
        parts.append(f"{'touch' if p == 0 else f'near {p:g}%'}: {sum(res[k]['n'] for k in ids) / len(ids):.0f} "
                     f"trades and {fmt(avg(ids, 'avg_r'))}R per trade on average across its 12 cells")
    nd = [s for k, s in splits.items()]
    new_n = sum(s["new_day_n"] for s in nd)
    new_r = sum(s["new_day_total_r"] for s in nd) / new_n if new_n else float("nan")
    er_n = sum(s["earlier_n"] for s in nd)
    er_r = sum(s["earlier_total_r"] for s in nd) / er_n if er_n else float("nan")
    tw_r = sum(s["twin_on_earlier_total_r"] for s in nd) / er_n if er_n else float("nan")
    return ("; ".join(parts) + ". "
            f"Pooled over the 24 near cells, the new-day trades averaged {fmt(new_r)}R ({new_n} trades), and the "
            f"earlier entries averaged {fmt(er_r)}R ({er_n} trades) against {fmt(tw_r)}R for the touch entries "
            f"they replaced. Cells meeting the finalist rule: {eligible_n}.")


# ----------------------------------------------------------------- main

def main():
    cl = cells()
    G.scan, G.entry_key, G.neighbors = scan, entry_key, make_neighbors(cl)
    start, end = bt.BUILD
    assert end < bt.SEALED_START
    res, meta = G.window(start, end, "near_build", cl, G.GRID_DRAWS)
    finalists, elig, luck = G.select(res)
    ok, lines = reproduce(res)
    print("\n".join(lines))
    print(f"reproduction: W01-W12 {'REPRODUCE' if ok else 'DO NOT REPRODUCE'} out/grid_build_cells.csv; "
          f"{len(res)} cells run")
    by = {settings(v["cell"]): k for k, v in res.items()}
    splits = {k: dict(split(v["trades"], res[twin(v["cell"], by)]["trades"]), twin=twin(v["cell"], by))
              for k, v in res.items() if v["cell"]["near"] > 0}
    meta.update(luck=luck, eligible=elig, finalists=finalists, reproduced=ok, nears=list(NEARS),
                sealed_opened=False)
    if not ok:
        bt.write_json(OUT / "meta_failed.json", dict(meta, reproduction=lines))
        raise SystemExit("reproduction gate FAILED: no report written")
    near_elig = [k for k in elig if k.startswith("N")]
    meta["verdict"] = verdict(res, splits, len(near_elig))
    dump(res, meta, splits)
    write_report(res, meta, splits, lines)
    print(f"effective N {luck['n_eff']}; eligible {elig}")
    if near_elig:
        print(f"STOP: near cells {near_elig} meet the A1 finalist rule. The sealed window stays shut: name a new future window to test them.")
    print(f"report: {REPORT}")


if __name__ == "__main__":
    main()
