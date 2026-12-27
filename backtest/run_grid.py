"""The 128-cell five-minute gap and go grid (RULES.md A1 narrowed by A2; backtest/GRID_PLAN.md).

  python3 backtest/run_grid.py --build-only  # all 128 cells on the build window -> out/
  python3 backtest/run_grid.py --final       # build -> finalists -> sealed once -> GRID_RESULTS.md

Cells: exit set R/P/V/E x hold flat/overnight x gap 3/5% x trend SMA200 / SMA50+SPY&QQQ regime
x RVOL on/off x 60-session resistance off/on. G001 = V0. 10/15-min cells are tabled (A2).

Shared code only: filters = gap_and_go.evaluate (one call per scanner-B mark, with the 60-session
resistance value attached) and gap_and_go.variant_pass per entry variant; stops = gap_and_go.initial_stop;
exits = gap_and_go.simulate_exits; random control = gap_and_go.random_entry_control. The data pipeline, the
09:25 list and the warm-up drops are bt.py's, the same ones run_v0.py uses.
"""
from __future__ import annotations

import argparse
import itertools
import math
import statistics
import sys
import time
import zlib
from collections import defaultdict
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import bt                                    # noqa: E402
import config as C                           # noqa: E402
import gap_and_go                                   # noqa: E402
from market_calendar import at               # noqa: E402

EXIT_SETS = {"R": "swing_trail", "P": "ema_trail", "V": "wide_targets", "E": "baseline"}
MODES = dict(EXIT_SETS, VW="vw")
W_EXITS = ("VW", "R", "E")                   # A3: VWAP exit, swing-trail on the W stop, hard stop only
W_FILTERS = ("prior_high", "res60")          # A3: (a) above yesterday's high, (b) above the 60-session high
HOLDS = ("flat", "overnight")
GAPS = (3.0, 5.0)
TRENDS = ("sma200", "sma50_regime")
RVOLS = ("on", "off")
RESISTS = ("off", "on")
GRID_DRAWS = 200                             # A1: 200 random draws per cell
SEALED_DRAWS = C.RANDOM_CONTROL_DRAWS        # §6 test on the sealed window: 500, as for V0
DSR_MIN = 0.90
MIN_BUILD_TRADES = 30
TOP_K = 5
CLUSTER_RHO = 0.5                            # design choice: cells whose daily P&L correlate above 0.5 share a cluster
EULER = 0.5772156649015329
ND = statistics.NormalDist()


def cells() -> list:
    out = []
    for k, (e, h, g, tr, rv, rs) in enumerate(itertools.product(EXIT_SETS, HOLDS, GAPS, TRENDS, RVOLS, RESISTS), 1):
        out.append({"id": f"G{k:03d}", "family": "GAP_AND_GO", "exit": e, "hold": h, "gap": g, "trend": tr, "rvol": rv,
                    "res": rs})
    for k, (df, e, h) in enumerate(itertools.product(W_FILTERS, W_EXITS, HOLDS), 1):       # A3: W01-W12
        out.append({"id": f"W{k:02d}", "family": "W", "exit": e, "hold": h, "filter": df})
    return out


def entry_key(c):
    if c["family"] == "W":
        return ("W", c["filter"])
    return (c["gap"], c["trend"], c["rvol"], c["res"])


def label(c):
    if c["family"] == "W":
        return f"W {c['exit']} {c['hold']} {'above prior high' if c['filter'] == 'prior_high' else 'above 60-session high'}"
    return (f"{c['exit']} {c['hold']} gap≥{c['gap']:g}% "
            f"{'SMA200' if c['trend'] == 'sma200' else 'SMA50+regime'} RVOL {c['rvol']} res {c['res']}")


# ----------------------------------------------------------------- signals

def index_data():
    return ({s: bt.m5(s) for s in ("SPY", "QQQ")}, {s: bt.daily(s) for s in ("SPY", "QQQ")})


def scan(cands: list, cell_list=None) -> dict:
    """{cand.key: {entry_key: (mark, ev)}} - the first scanner-B mark each entry variant passes."""
    ib, idl = index_data()
    cl = cell_list or cells()
    eks = sorted({entry_key(c) for c in cl if c["family"] == "GAP_AND_GO"})
    wks = sorted({entry_key(c) for c in cl if c["family"] == "W"})
    out = {}
    for c in cands:
        reg_ok, _ = gap_and_go.regime_ok(ib, idl, c.day)
        t200 = gap_and_go.d2_prior_close_above_sma(c.daily, c.day, bt.WARMUP_DAILY)[0]
        t50 = gap_and_go.d2_prior_close_above_sma(c.daily, c.day, bt.ALT_SMA)[0] and reg_ok
        c.extra.update(regime=reg_ok, t200=t200, t50=t50)
        live = [ek for ek in eks if c.pm_gap >= ek[0] and (t200 if ek[1] == "sma200" else t50)]
        found = {}
        if live:
            for m in bt.marks(c.day, c.close):
                ev = gap_and_go.evaluate(c.daily, c.bars, c.day, m, c.close, resistance_sessions=bt.RES_SESSIONS)
                for ek in live:
                    if ek in found:
                        continue
                    if gap_and_go.variant_pass(ev, min_gap=ek[0], trend_ok=None if ek[1] == "sma200" else t50,
                                        rvol_on=ek[2] == "on", resistance_on=ek[3] == "on"):
                        found[ek] = (m, ev)
                if len(found) == len(live):
                    break
        if wks and t200:                      # A3: SMA200 is required in every W cell
            todo = [wk for wk in wks]
            for m in bt.marks(c.day, c.close):
                ev = gap_and_go.evaluate_vwap(c.daily, c.bars, c.day, m, c.close, resistance_sessions=bt.RES_SESSIONS)
                for wk in todo:
                    if wk not in found and gap_and_go.vwap_variant_pass(ev, wk[1]):
                        found[wk] = (m, ev)
                if all(wk in found for wk in todo):
                    break
        out[c.key] = found
    return out


# ----------------------------------------------------------------- trades

class Sim:
    """Per-candidate caches: regular-hours bars, EMA line, next open, random draws."""

    def __init__(self):
        self.rth, self.ema, self.nopen, self.rnd = {}, {}, {}, {}

    def get(self, c):
        if c.key not in self.rth:
            self.rth[c.key] = bt.day_rth(c)
            self.ema[c.key] = gap_and_go.ema_line(c.bars, c.day, c.close)
            self.nopen[c.key] = bt.next_open(c)
        return self.rth[c.key], self.ema[c.key], self.nopen[c.key]

    def trade(self, c, ev, mark, exit_set, hold, family="GAP_AND_GO", slip=C.SLIPPAGE_PCT_PER_SIDE):
        rth, ema, nop = self.get(c)
        mode = MODES[exit_set]
        if family == "W":
            stop = ev["stop"]                 # A3: signal-bar low * 0.99 for every W exit
        else:
            stop = gap_and_go.initial_stop(ev["lod"], ev.get("pmh"), gap_and_go.STOP_RULE[mode])
        idx = gap_and_go.entry_index_after_signal(rth, ev["signal_bar"])
        if idx is None:
            return {"status": "no_entry_bar"}
        r = gap_and_go.simulate_exits(rth, idx, stop, mode=mode, force_close=gap_and_go.force_close_time(c.day, c.close),
                               slippage_pct=slip, commission_per_share=C.COMMISSION_PER_SHARE,
                               ema=ema if mode in gap_and_go.EXIT_TARGETS_R else None,
                               overnight=hold == "overnight", next_open=nop if hold == "overnight" else None)
        if r["status"] != "ok":
            return {"status": r["status"]}
        held = r.get("held_overnight", False)
        return {"status": "ok", "date": c.day.isoformat(), "symbol": c.sym, "alert_time": mark.strftime("%H:%M"),
                "signal_bar": ev["signal_bar"][11:16],      # a4.py places the signal from this
                "entry": r["entry"], "stop": stop, "R": r["R"], "r_net": r["r_multiple"], "r_gross": r["gross_r"],
                "ambiguous": r["ambiguous"], "held": held,
                "overnight_unavailable": hold == "overnight" and nop is None,
                "exit_date": c.next_day if held else c.day,
                "exit_time": "09:30" if held else r["exits"][-1]["time"],
                "exits": "; ".join(f"{e['time']} {e['reason']} {e['fraction']:.2f}@{e['fill']:.4f}" for e in r["exits"])}

    def draws(self, c, exit_set, hold, n, family="GAP_AND_GO"):
        k = (c.key, exit_set, hold, n, family)
        if k not in self.rnd:
            rth, ema, nop = self.get(c)
            mode = MODES[exit_set]
            seed = zlib.crc32(f"{c.day.isoformat()}|{c.sym}".encode())
            self.rnd[k] = gap_and_go.random_entry_control(
                rth, c.day, n=n, seed=seed, close=c.close, mode=mode, slippage_pct=C.SLIPPAGE_PCT_PER_SIDE,
                pmh=gap_and_go.premarket_high(c.bars, c.day),   # the trades' PMH (04:00-09:30), not the 09:25 list's
                ema=ema if mode in gap_and_go.EXIT_TARGETS_R else None,
                overnight=hold == "overnight", next_open=nop if hold == "overnight" else None,
                stop_rule="signal_bar_low" if family == "W" else None)
        return self.rnd[k]


def run_cells(cands, sig, sim, days, draws, cell_list, basket_sharpe, spy_sharpe):
    by_key = {c.key: c for c in cands}
    res = {}
    for cell in cell_list:
        ek = entry_key(cell)
        trades, rnd = [], []
        for key, found in sig.items():
            if ek not in found:
                continue
            c = by_key[key]
            m, ev = found[ek]
            t = sim.trade(c, ev, m, cell["exit"], cell["hold"], cell["family"])
            if t["status"] != "ok":
                continue
            trades.append(t)
            rnd.append(sim.draws(c, cell["exit"], cell["hold"], draws, cell["family"]))
        res[cell["id"]] = stats(cell, trades, rnd, days, draws, basket_sharpe, spy_sharpe)
    return res


def draw_averages(per_trade, n):
    per_trade = [x for x in per_trade if x]
    if not per_trade:
        return []
    return [sum(x[k % len(x)] for x in per_trade) / len(per_trade) for k in range(n)]


def moments(x):
    n = len(x)
    if n < 3:
        return float("nan"), float("nan"), float("nan"), float("nan")
    m = sum(x) / n
    v = sum((a - m) ** 2 for a in x) / n
    if v <= 0:
        return m, 0.0, float("nan"), float("nan")
    s = math.sqrt(v)
    sk = sum((a - m) ** 3 for a in x) / n / s ** 3
    ku = sum((a - m) ** 4 for a in x) / n / s ** 4
    return m, s, sk, ku


def stats(cell, trades, rnd, days, draws, basket_sharpe, spy_sharpe):
    trades = sorted(trades, key=lambda t: (t["exit_date"], t["exit_time"], t["symbol"]))
    rs = [t["r_net"] for t in trades]
    dr = bt.daily_r(trades, days)
    rets = [r * C.RISK_PER_TRADE_PCT / 100.0 for r in dr]
    m, s, sk, ku = moments(rets)
    avgs = draw_averages(rnd, draws)
    tot = defaultdict(float)
    for t in trades:
        tot[t["symbol"]] += t["r_net"]
    top = max(tot, key=tot.get) if tot else None
    wo = [t["r_net"] for t in trades if t["symbol"] != top]
    sh = bt.sharpe(rets)
    return {
        "cell": cell, "n": len(rs), "avg_r": bt.mean(rs) if rs else float("nan"),
        "avg_r_gross": bt.mean([t["r_gross"] for t in trades]) if rs else float("nan"),
        "total_r": sum(rs), "win_rate": sum(1 for r in rs if r > 0) / len(rs) if rs else float("nan"),
        "sharpe": sh, "t": sh * math.sqrt(len(days) / 252.0) if sh == sh else float("nan"),
        "sr_daily": (m / s) if s and s > 0 else float("nan"), "skew": sk, "kurt": ku, "T": len(days),
        "max_dd": bt.max_drawdown(rs), "under_water": bt.longest_under_water(dr),
        "random_pctl": bt.percentile_of(bt.mean(rs), avgs) if rs and avgs else float("nan"),
        "random_avg": bt.mean(avgs) if avgs else float("nan"),
        "ambiguous": sum(1 for t in trades if t["ambiguous"]),
        "held": sum(1 for t in trades if t["held"]),
        "overnight_unavailable": sum(1 for t in trades if t["overnight_unavailable"] and not t["held"]),
        "top_ticker": top, "avg_r_wo_top": bt.mean(wo) if wo else float("nan"),
        "bh_spy": spy_sharpe, "bh_basket": basket_sharpe,
        "daily_r": dr, "trades": trades,
    }


# ----------------------------------------------------------------- selection

def cluster_count(series: dict, rho=CLUSTER_RHO):
    """Effective number of independent cells: average-linkage clustering on 1 - correlation of
    daily P&L, merging while the average correlation between clusters is above rho. Cells with
    no variance (no trades) form one cluster. Also returns the eigenvalue participation ratio."""
    ids = [k for k, v in series.items() if np.std(v) > 0]
    flat = [k for k in series if k not in ids]
    if not ids:
        return (1 if flat else 0), float("nan"), {}
    X = np.array([series[k] for k in ids], dtype=float)
    R = np.corrcoef(X)
    clusters = [[i] for i in range(len(ids))]
    while len(clusters) > 1:
        best, pair = -2.0, None
        for a in range(len(clusters)):
            for b in range(a + 1, len(clusters)):
                v = float(np.mean(R[np.ix_(clusters[a], clusters[b])]))
                if v > best:
                    best, pair = v, (a, b)
        if best <= rho:
            break
        a, b = pair
        clusters[a] = clusters[a] + clusters[b]
        del clusters[b]
    ev = np.linalg.eigvalsh(R)
    pr = float(ev.sum() ** 2 / (ev ** 2).sum())
    member = {ids[i]: n for n, cl in enumerate(clusters) for i in cl}
    return len(clusters) + (1 if flat else 0), pr, member


def exp_max_z(n: float) -> float:
    """Expected maximum of n independent standard normals (Bailey & Lopez de Prado 2014)."""
    if n < 2:
        return 0.0
    return (1 - EULER) * ND.inv_cdf(1 - 1.0 / n) + EULER * ND.inv_cdf(1 - 1.0 / (n * math.e))


def deflated_sharpe(st: dict, sr0: float) -> float:
    sr, T, sk, ku = st["sr_daily"], st["T"], st["skew"], st["kurt"]
    if not (sr == sr) or T < 3 or not (sk == sk):
        return float("nan")
    den = 1 - sk * sr + (ku - 1) / 4.0 * sr ** 2
    if den <= 0:
        return float("nan")
    return ND.cdf((sr - sr0) * math.sqrt(T - 1) / math.sqrt(den))


def neighbors(cell, by_settings):
    out = []
    if cell["family"] == "W":
        for part, opts in (("filter", W_FILTERS), ("exit", W_EXITS), ("hold", HOLDS)):
            for o in opts:
                if o != cell[part]:
                    n = dict(cell, **{part: o})
                    out.append(by_settings[("W", n["filter"], n["exit"], n["hold"])])
        return out
    for part, opts in (("exit", tuple(EXIT_SETS)), ("hold", HOLDS), ("gap", GAPS), ("trend", TRENDS),
                       ("rvol", RVOLS), ("res", RESISTS)):
        for o in opts:
            if o != cell[part]:
                n = dict(cell, **{part: o})
                out.append(by_settings[(n["exit"], n["hold"], n["gap"], n["trend"], n["rvol"], n["res"])])
    return out


def select(res: dict):
    series = {k: v["daily_r"] for k, v in res.items()}
    n_eff, pr, member = cluster_count(series)
    srs = [v["sr_daily"] for v in res.values() if v["sr_daily"] == v["sr_daily"]]
    var_sr = statistics.pvariance(srs) if len(srs) > 1 else 0.0
    sr0_eff = math.sqrt(var_sr) * exp_max_z(n_eff)
    sr0_all = math.sqrt(var_sr) * exp_max_z(len(res))
    by_settings = {(("W", v["cell"]["filter"], v["cell"]["exit"], v["cell"]["hold"]) if v["cell"]["family"] == "W" else
                    (v["cell"]["exit"], v["cell"]["hold"], v["cell"]["gap"], v["cell"]["trend"], v["cell"]["rvol"],
                     v["cell"]["res"])): k for k, v in res.items()}
    for k, v in res.items():
        v["dsr"] = deflated_sharpe(v, sr0_eff)
        v["dsr_nall"] = deflated_sharpe(v, sr0_all)
        nb = [res[x]["avg_r"] for x in neighbors(v["cell"], by_settings)]
        nb = [x for x in nb if x == x]
        v["nb_median"] = statistics.median(nb) if nb else float("nan")
        v["cluster"] = member.get(k)
        v["eligible"] = bool(v["n"] >= MIN_BUILD_TRADES and v["avg_r"] > 0 and v["dsr"] == v["dsr"]
                             and v["dsr"] >= DSR_MIN and v["nb_median"] == v["nb_median"] and v["nb_median"] > 0)
    elig = sorted([k for k, v in res.items() if v["eligible"]], key=lambda k: -res[k]["dsr"])
    T = next(iter(res.values()))["T"]
    luck = {"n_eff": n_eff, "participation_ratio": pr, "var_sr_daily": var_sr,
            "n_all": len(res), "sr0_eff_annual": sr0_eff * math.sqrt(252), "sr0_nall_annual": sr0_all * math.sqrt(252),
            "null_luck_eff_annual": exp_max_z(n_eff) / math.sqrt(T) * math.sqrt(252),
            "null_luck_nall_annual": exp_max_z(len(res)) / math.sqrt(T) * math.sqrt(252), "T": T}
    return elig[:TOP_K], elig, luck


# ----------------------------------------------------------------- windows

def window(start, end, tag, cell_list, draws):
    t0 = time.monotonic()
    log_rows = []
    cands = bt.build_candidates(start, end, log_rows)
    print(f"[{tag}] {len(log_rows)} gap days, {len(cands)} candidates ({time.monotonic() - t0:.0f}s)", flush=True)
    sig = scan(cands, cell_list)
    print(f"[{tag}] signals scanned ({time.monotonic() - t0:.0f}s)", flush=True)
    days = bt.sessions(start, end)
    basket = bt.bh_sharpe(sorted({c.sym for c in cands}), days)
    spy = bt.bh_sharpe(["SPY"], days)
    sim = Sim()
    res = run_cells(cands, sig, sim, days, draws, cell_list, basket, spy)
    print(f"[{tag}] {len(cell_list)} cells run ({time.monotonic() - t0:.0f}s)", flush=True)
    meta = {"start": start.isoformat(), "end": end.isoformat(), "gap_days": len(log_rows), "candidates": len(cands),
            "sessions": len(days), "bh_spy": spy, "bh_basket": basket, "seconds": round(time.monotonic() - t0, 1),
            "regime_days_ok": sum(1 for c in cands if c.extra.get("regime")),
            "outcomes": dict(__import__("collections").Counter(bt.bucket(r["outcome"]) for r in log_rows))}
    return res, meta


def dump(res, meta, tag):
    rows = []
    for k, v in res.items():
        c = v["cell"]
        rows.append({"id": k, "family": c["family"], "exit": c["exit"], "hold": c["hold"], "gap": c.get("gap"),
                     "trend": c.get("trend"), "rvol": c.get("rvol"), "res": c.get("res"), "filter": c.get("filter"),
                     **{x: v.get(x) for x in ("n", "avg_r", "avg_r_gross", "total_r", "win_rate", "sharpe", "t",
                                              "max_dd", "under_water", "random_pctl", "random_avg", "ambiguous",
                                              "held", "overnight_unavailable", "top_ticker", "avg_r_wo_top",
                                              "dsr", "dsr_nall", "nb_median", "cluster", "eligible",
                                              "bh_spy", "bh_basket")}})
    bt.write_csv(bt.OUT / f"grid_{tag}_cells.csv", rows)
    trades = [dict(t, cell=k) for k, v in res.items() for t in v["trades"]]
    bt.write_csv(bt.OUT / f"grid_{tag}_trades.csv", trades)
    daily = {k: v["daily_r"] for k, v in res.items()}
    bt.write_json(bt.OUT / f"grid_{tag}_daily_r.json", daily)
    bt.write_json(bt.OUT / f"grid_{tag}_meta.json", meta)


def check_v0(res) -> str:
    """G001 must reproduce run_v0's build trades exactly."""
    import pandas as pd
    p = bt.OUT / "v0_build_trades.csv"
    if not p.exists():
        return "V0 check: out/v0_build_trades.csv missing (run run_v0.py first)"
    v0 = pd.read_csv(p)
    g = res["G001"]["trades"]
    a = sorted((t["date"], t["symbol"], round(t["r_net"], 10)) for t in g)
    b = sorted((str(r.date), str(r.symbol), round(float(r.r_net), 10)) for r in v0.itertuples())
    same = a == b
    return (f"V0 check: G001 {'REPRODUCES' if same else 'DOES NOT REPRODUCE'} run_v0 build trades "
            f"({len(a)} vs {len(b)} trades, avg {bt.mean([x[2] for x in a]):+.6f}R vs {bt.mean([x[2] for x in b]):+.6f}R)")


def mix_value(a: list, b: list) -> dict:
    ra = np.array(a) * C.RISK_PER_TRADE_PCT / 100.0
    rb = np.array(b) * C.RISK_PER_TRADE_PCT / 100.0
    rho = float(np.corrcoef(ra, rb)[0, 1]) if ra.std() > 0 and rb.std() > 0 else float("nan")
    return {"rho": rho, "sharpe_a": bt.sharpe(list(ra)), "sharpe_b": bt.sharpe(list(rb)),
            "sharpe_mix": bt.sharpe(list((ra + rb) / 2))}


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
    cl = cells()
    res, meta = window(*bt.BUILD, "build", cl, GRID_DRAWS)
    finalists, elig, luck = select(res)
    meta.update(luck=luck, finalists=finalists, eligible=elig, v0_check=check_v0(res))
    dump(res, meta, "build")
    print(meta["v0_check"])
    print(f"effective N {luck['n_eff']} (participation ratio {luck['participation_ratio']:.1f}); "
          f"eligible {len(elig)}; finalists {finalists}")
    import grid_report
    if a.build_only:
        if bt.DEV:
            grid_report.write(res, meta)
        return
    sealed, smeta = None, None
    if finalists:
        end = bt.sealed_end()
        bt.open_sealed("GRID_FINALISTS", f"sealed {bt.SEALED_START}..{end}, finalists {','.join(finalists)} "
                                         f"chosen on build data")
        fl = [res[k]["cell"] for k in finalists] + [res["G001"]["cell"]]
        sealed, smeta = window(bt.SEALED_START, end, "sealed", fl, SEALED_DRAWS)
        dump(sealed, smeta, "sealed")
    grid_report.write(res, meta, sealed, smeta)


if __name__ == "__main__":
    main()
