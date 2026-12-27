"""RULES.md A4: the fair random-entry control. Diagnostic only; binds only a future window.

Primary  per cell, one random signal bar (closing 10:05-15:30) on EVERY candidate day of the cell
         (09:25 list + warm-up + the cell's day-level filters), with the cell's stop rule, exits,
         hold and costs; draw k's average = mean over those days; 200 draws. The draw is
         gap_and_go.random_entry_control, which takes no signal input at all.
Secondary on the days the cell fired, random bars at or after the real signal bar only
         (and, for reference, before it), 200 draws.

Frozen rule 3 (RESULTS.md, GRID_RESULTS.md) stays the official test; nothing here changes a
verdict or the finalist selection. Sealed numbers are computed only for V0 and for cells that
run_grid.py already scored on the sealed window (each window open is logged once).

  python3 backtest/a4.py
"""
from __future__ import annotations

import json
import multiprocessing as mp
import random
import sys
import zlib
from collections import defaultdict
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import bt                                    # noqa: E402
import config as C                           # noqa: E402
import run_grid as G                         # noqa: E402
import gap_and_go                                   # noqa: E402

DRAWS = 200
LABEL = "diagnostic, A4; binds only a future window"

# ----------------------------------------------------------------- candidate days and draws


def day_flags(c, ib, idl) -> dict:
    """Day-level facts A4 needs (no intraday price): trend, regime, open gap."""
    reg = gap_and_go.regime_ok(ib, idl, c.day)[0]
    g = gap_and_go.d3_gap(c.bars, c.daily, c.day)[1]
    return {"t200": gap_and_go.d2_prior_close_above_sma(c.daily, c.day, bt.WARMUP_DAILY)[0],
            "t50": gap_and_go.d2_prior_close_above_sma(c.daily, c.day, bt.ALT_SMA)[0] and reg,
            "open_gap": g, "pm_gap": c.pm_gap}


def candidate_day(flags: dict, cell: dict) -> bool:
    """A4: the cell's day-level filters only. Never reads a signal bar."""
    g = flags["open_gap"]
    if cell["family"] == "W":
        return bool(flags["t200"] and g is not None and g >= C.D3_MIN_GAP_PCT)
    trend = flags["t200"] if cell["trend"] == "sma200" else flags["t50"]
    return bool(trend and flags["pm_gap"] >= cell["gap"] and g is not None and g >= cell["gap"])


def combo(cell) -> tuple:
    return (cell["family"] == "W", cell["exit"], cell["hold"])


def sim_kw(sim, c, cmb):
    w, ex, hold = cmb
    rth, ema, nop = sim.get(c)
    mode = G.MODES[ex]
    on = hold == "overnight"
    return rth, dict(mode=mode, slippage_pct=C.SLIPPAGE_PCT_PER_SIDE, pmh=gap_and_go.premarket_high(c.bars, c.day),
                     ema=ema if mode in gap_and_go.EXIT_TARGETS_R else None, overnight=on,
                     next_open=nop if on else None, stop_rule="signal_bar_low" if w else None)


def primary_draws(sim, c, cmb, n=DRAWS):
    """A4 primary: gap_and_go.random_entry_control over the whole entry window. Seeded by the day and
    the exit combo only; no signal argument exists."""
    rth, kw = sim_kw(sim, c, cmb)
    seed = zlib.crc32(f"{c.day.isoformat()}|{c.sym}|A4|{cmb}".encode())
    return gap_and_go.random_entry_control(rth, c.day, n=n, seed=seed, close=c.close, **kw)


def split_draws(sim, c, cmb, sig_idx, n=DRAWS):
    """A4 secondary: (before, at-or-after) the real signal bar, same stop rule / exits / costs."""
    rth, kw = sim_kw(sim, c, cmb)
    idxs = gap_and_go.signal_indices_in_window(rth, c.day, c.close)
    lows = rth["low"].to_numpy(dtype=float)
    fc = gap_and_go.force_close_time(c.day, c.close)
    rule = kw.pop("stop_rule") or gap_and_go.STOP_RULE[kw["mode"]]
    pmh = kw.pop("pmh")
    out = []
    for part, pool in (("before", [i for i in idxs if i < sig_idx]), ("after", [i for i in idxs if i >= sig_idx])):
        rng, rs = random.Random(zlib.crc32(f"{c.day}|{c.sym}|{cmb}|{sig_idx}|{part}".encode())), []
        for _ in range(n if pool else 0):
            for _t in range(20):
                i = rng.choice(pool)
                stop = gap_and_go.initial_stop(float(lows[:i + 1].min()), pmh, rule, bar_low=float(lows[i]))
                r = gap_and_go.simulate_exits(rth, i + 1, stop, force_close=fc, **kw)
                if r["status"] == "ok":
                    rs.append(r["r_multiple"])
                    break
        out.append(rs)
    return out


def avgs(per, n=DRAWS):
    per = [x for x in per if x]
    return [sum(x[k % len(x)] for x in per) / len(per) for k in range(n)] if per else []


# ----------------------------------------------------------------- parallel driver (fork)

_CANDS: list = []
_JOBS: dict = {}


def _work(i):
    c = _CANDS[i]
    sim = G.Sim()
    prim = {cmb: primary_draws(sim, c, cmb) for cmb in _JOBS[i]["primary"]}
    sec = {(cmb, s): split_draws(sim, c, cmb, s) for cmb, s in _JOBS[i]["split"]}
    return i, prim, sec


def run_window(window, start, end, cell_list, trades: pd.DataFrame, real: dict):
    global _CANDS, _JOBS
    cands = bt.build_candidates(start, end, [])
    ib, idl = G.index_data()
    flags = [day_flags(c, ib, idl) for c in cands]
    pos = {c.key: i for i, c in enumerate(cands)}
    members = {cell["id"]: [i for i, fl in enumerate(flags) if candidate_day(fl, cell)] for cell in cell_list}
    jobs = defaultdict(lambda: {"primary": set(), "split": set()})
    for cell in cell_list:
        for i in members[cell["id"]]:
            jobs[i]["primary"].add(combo(cell))
    sim0 = G.Sim()
    sig_of = {}
    cells = {c["id"]: c for c in cell_list}
    for row in trades.itertuples():
        if row.cell not in cells:
            continue
        i = pos[f"{row.date}|{row.symbol}"]
        rth, _, _ = sim0.get(cands[i])
        if getattr(row, "signal_bar", None) and isinstance(row.signal_bar, str):
            sig = int(rth.index.searchsorted(pd.Timestamp(f"{row.date} {row.signal_bar}", tz=bt.ET)))
        else:
            sig = int(rth.index.searchsorted(pd.Timestamp(f"{row.date} {row.alert_time}", tz=bt.ET) - gap_and_go.BAR))
        sig_of[(row.cell, i)] = sig
        jobs[i]["split"].add((combo(cells[row.cell]), sig))
    _CANDS, _JOBS = cands, dict(jobs)
    with mp.get_context("fork").Pool(max(1, mp.cpu_count() - 2)) as pool:
        got = pool.map(_work, sorted(_JOBS), chunksize=8)
    prim = {i: p for i, p, _ in got}
    sec = {i: s for i, _, s in got}
    out = {}
    for cid, cell in cells.items():
        cmb = combo(cell)
        pa = avgs([prim[i][cmb] for i in members[cid]])
        tr = [(i, s) for (cc, i), s in sig_of.items() if cc == cid]
        before = avgs([sec[i][(cmb, s)][0] for i, s in tr])
        after = avgs([sec[i][(cmb, s)][1] for i, s in tr])
        r = real.get(cid)
        out[cid] = {"cell": cid, "label": G.label(cell), "window": window, "real_avg_r": r,
                    "candidate_days": len(members[cid]), "trades": len(tr),
                    "a4_primary_mean": bt.mean(pa) if pa else None,
                    "a4_primary_pctl": bt.percentile_of(r, pa) if pa and r == r else None,
                    "a4_after_mean": bt.mean(after) if after else None,
                    "a4_after_pctl": bt.percentile_of(r, after) if after and r == r else None,
                    "before_mean": bt.mean(before) if before else None,
                    "before_pctl": bt.percentile_of(r, before) if before and r == r else None}
    return out


# ----------------------------------------------------------------- reports

def fmt(x, d=3, sign=True):
    return "n/a" if x is None or x != x else (f"{x:+.{d}f}" if sign else f"{x:.{d}f}")


def table(rows, frozen: dict) -> list:
    L = ["| cell | settings | window | trades | avg R | frozen rule-3 pctl | A4 primary: random avg, pctl | "
         "A4 secondary (at/after signal): random avg, pctl | before signal: random avg, pctl |",
         "|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        L.append(f"| {r['cell']} | {r['label']} | {r['window']} | {r['trades']} | {fmt(r['real_avg_r'])} | "
                 f"{fmt(frozen.get((r['cell'], r['window'])), 0, False)} | "
                 f"{fmt(r['a4_primary_mean'])}, {fmt(r['a4_primary_pctl'], 0, False)} | "
                 f"{fmt(r['a4_after_mean'])}, {fmt(r['a4_after_pctl'], 0, False)} | "
                 f"{fmt(r['before_mean'])}, {fmt(r['before_pctl'], 0, False)} |")
    return L


def insert(path: Path, marker: str, before: str, lines: list):
    text = path.read_text()
    if marker in text:
        a = text.index(marker)
        b = text.index("\n## ", a + 1)
        text = text[:a] + text[b + 1:]
    text = text.replace(before, "\n".join(lines) + "\n\n" + before, 1)
    path.write_text(text)


def main():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--exits", help="recompute only cells with these exit sets (e.g. P,V); others kept from "
                                    "out/a4_control.json")
    a = ap.parse_args()
    keep = json.loads((bt.OUT / "a4_control.json").read_text()) if a.exits else None
    cl = [c for c in G.cells() if not a.exits or c["exit"] in a.exits.split(",")]
    bcells = pd.read_csv(bt.OUT / "grid_build_cells.csv")
    real_b = dict(zip(bcells["id"], bcells["avg_r"]))
    frozen = {(k, "build"): v for k, v in zip(bcells["id"], bcells["random_pctl"])}
    res = run_window("build", *bt.BUILD, cl, pd.read_csv(bt.OUT / "grid_build_trades.csv"), real_b)
    sealed = {}
    v0s = json.loads((bt.OUT / "v0_sealed_summary.json").read_text())
    vt = pd.read_csv(bt.OUT / "v0_sealed_trades.csv").assign(cell="G001")
    sc = bt.OUT / "grid_sealed_cells.csv"
    scored = pd.read_csv(sc) if sc.exists() else pd.DataFrame(columns=["id", "avg_r", "random_pctl"])
    ids = sorted(set(scored["id"]) | {"G001"})
    st = pd.read_csv(bt.OUT / "grid_sealed_trades.csv") if (bt.OUT / "grid_sealed_trades.csv").exists() else vt
    if "G001" not in set(st["cell"]):
        st = pd.concat([st, vt])
    real_s = dict(zip(scored["id"], scored["avg_r"]))
    real_s["G001"] = v0s["avg_r_net"]
    frozen.update({(k, "sealed"): v for k, v in zip(scored["id"], scored["random_pctl"])})
    frozen_v0 = {("G001", "sealed"): v0s["random_pctl"],     # RESULTS.md: V0's own 500-draw rule-3 percentile
                 ("G001", "build"): json.loads((bt.OUT / "v0_build_summary.json").read_text())["random_pctl"]}
    sc_cells = [c for c in cl if c["id"] in ids]
    if sc_cells:
        bt.sealed_read("A4", [c["id"] for c in sc_cells])
    sealed = run_window("sealed", bt.SEALED_START, bt.sealed_end(), sc_cells, st, real_s) if sc_cells else {}
    if keep:
        res = {**keep["build"], **res}
        sealed = {**keep["sealed"], **sealed}
    bt.write_json(bt.OUT / "a4_control.json", {"label": LABEL, "draws": DRAWS, "build": res, "sealed": sealed})
    # RESULTS.md: V0 (500-draw frozen percentile; A4 at 200 draws)
    v0rows = [res["G001"], sealed["G001"]]
    insert(bt.HERE / "RESULTS.md", "## A4 control", "## Variant ledger",
           ["## A4 control (" + LABEL + ")",
            "Amendment A4, added after the results were seen. The frozen rule-3 percentile (500 draws) stays the "
            "official test. A4 primary: one random bar on every candidate day (on the 09:25 list, full warm-up, "
            "SMA200 and open gap ≥ 3%), not only the days V0 fired; A4 secondary: random bars at or after the "
            "real signal bar on the days V0 fired. 200 draws each, same stop rule, exits and costs "
            "(`a4.py`, `out/a4_control.json`).", ""] + table(v0rows, frozen_v0))
    gr = bt.HERE / "GRID_RESULTS.md"
    if gr.exists():
        rows = [res[k] for k in sorted(res)] + [sealed[k] for k in sorted(sealed)]
        frozen_g = {**frozen, **frozen_v0}                  # G001's sealed rule-3 percentile
        frozen_g[("G001", "build")] = frozen[("G001", "build")]   # the grid's own 200-draw value on build
        insert(gr, "## A4 control", "## Tabled",
               ["## A4 control, every cell (" + LABEL + ")",
                "Amendment A4, added after the results were seen; the frozen rule-3 percentile (200 draws) stays "
                "the official number and drives nothing new. Primary: one random bar on every candidate day of the "
                "cell (09:25 list, warm-up, the cell's gap and trend filters; SMA200 and open gap ≥ 3% for W). "
                "Secondary: random bars at or after the real signal bar on the days the cell fired. Before-signal "
                "draws are shown for reference. 200 draws, the cell's own stop rule, exits, hold and costs "
                "(`a4.py`, `out/a4_control.json`).", ""] + table(rows, frozen_g))
    print(f"A4 done: {len(res)} build cells, sealed {sorted(sealed)}")


if __name__ == "__main__":
    main()
