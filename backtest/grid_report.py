"""Writes backtest/GRID_RESULTS.md from run_grid.py's results (GRID_PLAN.md "Reporting").
Every number comes from the res/meta objects that run_grid.py also dumps to out/."""
from __future__ import annotations

import statistics

import bt
import run_grid as G
from run_v0 import rule_checks, verdict

EXIT_WORDS = {
    "R": "**R, swing-trail (V0's exits).** The stop starts 1% below the day's low; 1R is the distance from "
         "the buy to the stop. A third is sold at 0.75R above the buy (a resting limit) and the stop moves to 1% "
         "below the buy; at 1R the stop moves to the buy; after that it follows the 5-minute swing lows up.",
    "P": "**P, EMA-trail.** The stop is 1% below the lower of the premarket high and the "
         "day's low; 1R is the distance from the buy to that stop. A third is sold at +1R and a third at +2R "
         "(resting limits). The last third is sold at the next bar's open after a 5-minute bar closes below its "
         "21-bar EMA. The stop never moves.",
    "V": "**V, wide targets.** The same as P, but the two thirds are sold at +1.3R and +3.0R.",
    "E": "**E, end of day only.** The same buy and starting stop as R, with no partial sale, no break-even and no "
         "trail.",
}


def f(x, d=2, sign=True):
    if x is None or (isinstance(x, float) and x != x):
        return "n/a"
    return f"{x:+.{d}f}" if sign else f"{x:.{d}f}"


def med(xs):
    xs = [x for x in xs if x == x]
    return statistics.median(xs) if xs else float("nan")


W_EXIT_WORDS = {
    "VW": "**VW, VWAP exit.** Everything is sold at the next bar's open after a 5-minute bar closes below "
          "session VWAP. The hard stop (1% below the signal bar's low) never moves.",
    "R": "**R, swing-trail management on the W stop.** A third at 0.75R, the stop to 1% below the buy, the stop to "
         "the buy at 1R, then the 5-minute swing-low trail; 1R is measured from the W stop.",
    "E": "**E, hard stop only.** No partial, no break-even, no trail.",
}


def gap_and_go_only(res):
    return {k: v for k, v in res.items() if v["cell"]["family"] == "GAP_AND_GO"}


def w_only(res):
    return {k: v for k, v in res.items() if v["cell"]["family"] == "W"}


def w_row(k, v):
    c = v["cell"]
    return (f"| {k} | {'prior high' if c['filter'] == 'prior_high' else '60-session high'} | {c['exit']} | {c['hold']} | "
            f"{v['n']} | {f(v['avg_r'], 3)} | {f(v['win_rate'] * 100 if v['n'] else None, 0, False)}% | {f(v['sharpe'])} | "
            f"{f(v['t'])} | {f(v['max_dd'], 1, False)} | {v['under_water']} | {f(v['random_pctl'], 0, False)} | "
            f"{f(v['dsr'], 2, False)} | {f(v['dsr_nall'], 2, False)} | {f(v['nb_median'], 3)} | "
            f"{'yes' if v['eligible'] else ''} |")


def w_vs_gap_and_go(res):
    L = ["| exit | hold | gap and go cells | gap and go median avg R | gap and go median Sharpe | W cells | W median avg R | W median Sharpe |",
         "|---|---|---|---|---|---|---|---|"]
    for e in ("R", "E", "P", "V", "VW"):
        for h in G.HOLDS:
            t = [v for v in gap_and_go_only(res).values() if v["cell"]["exit"] == e and v["cell"]["hold"] == h]
            w = [v for v in w_only(res).values() if v["cell"]["exit"] == e and v["cell"]["hold"] == h]
            cell = lambda vs, key, d: f(med([v[key] for v in vs]), d) if vs else "-"
            L.append(f"| {e} | {h} | {len(t) or '-'} | {cell(t, 'avg_r', 3)} | {cell(t, 'sharpe', 2)} | {len(w) or '-'} | "
                     f"{cell(w, 'avg_r', 3)} | {cell(w, 'sharpe', 2)} |")
    return L


def helped(res) -> str:
    T = gap_and_go_only(res)
    parts = (("hold", "hold", (("flat", "flat"), ("overnight", "overnight"))),
             ("gap", "gap", ((3.0, "≥ 3%"), (5.0, "≥ 5%"))),
             ("trend", "trend", (("sma200", "SMA200"), ("sma50_regime", "SMA50 + regime"))),
             ("rvol", "RVOL", (("on", "on"), ("off", "off"))),
             ("res", "resistance", (("off", "off"), ("on", "on"))),
             ("exit", "exit set", (("R", "R"), ("P", "P"), ("V", "V"), ("E", "E"))))
    out = []
    for part, name, opts in parts:
        xs = [f"{lab} {f(med([v['avg_r'] for v in T.values() if v['cell'][part] == o]), 3)}R" for o, lab in opts]
        out.append(f"{name} " + " vs ".join(xs))
    return "; ".join(out)


def part_table(res, part, opts, names):
    L = [f"| {names['_title']} | cells | median trades | median avg R | median Sharpe | cells with avg R > 0 |",
         "|---|---|---|---|---|---|"]
    for o in opts:
        vs = [v for v in res.values() if v["cell"][part] == o]
        L.append(f"| {names.get(o, o)} | {len(vs)} | {med([v['n'] for v in vs]):.0f} | {f(med([v['avg_r'] for v in vs]), 3)}R"
                 f" | {f(med([v['sharpe'] for v in vs]))} | {sum(1 for v in vs if v['avg_r'] > 0)} |")
    return L


def heat(res):
    L = ["| exit set | flat 15:51 | overnight |", "|---|---|---|"]
    for e in G.EXIT_SETS:
        row = [e]
        for h in G.HOLDS:
            vs = [v for v in res.values() if v["cell"]["exit"] == e and v["cell"]["hold"] == h]
            row.append(f"{f(med([v['avg_r'] for v in vs]), 3)}R (Sharpe {f(med([v['sharpe'] for v in vs]))})")
        L.append("| " + " | ".join(row) + " |")
    return L


def cell_row(k, v):
    c = v["cell"]
    return (f"| {k} | {c['exit']} | {c['hold']} | {c['gap']:g}% | {'200' if c['trend'] == 'sma200' else '50+reg'} | "
            f"{c['rvol']} | {c['res']} | {v['n']} | {f(v['avg_r'], 3)} | {f(v['win_rate'] * 100 if v['n'] else None, 0, False)}% | "
            f"{f(v['sharpe'])} | {f(v['t'])} | {f(v['max_dd'], 1, False)} | {v['under_water']} | "
            f"{f(v['random_pctl'], 0, False)} | {f(v['dsr'], 2, False)} | {f(v['nb_median'], 3)} | "
            f"{'yes' if v['eligible'] else ''} |")


def sealed_checks(v):
    rs = [t["r_net"] for t in v["trades"]]
    wo = [t["r_net"] for t in v["trades"] if t["symbol"] != v["top_ticker"]]
    ch = rule_checks(rs, v["random_pctl"], v["max_dd"], wo)
    return ch, verdict(ch)


def write(res, meta, sealed=None, smeta=None):
    luck = meta["luck"]
    fin = meta["finalists"]
    v0 = res["G001"]
    best = sorted(res, key=lambda k: -(res[k]["sharpe"] if res[k]["sharpe"] == res[k]["sharpe"] else -9))[:5]
    best_r = sorted([k for k in res if res[k]["n"] >= G.MIN_BUILD_TRADES],
                    key=lambda k: -(res[k]["avg_r"] if res[k]["avg_r"] == res[k]["avg_r"] else -9))[:5]
    pos = sum(1 for v in res.values() if v["avg_r"] > 0)
    ntot, nw = len(res), len(w_only(res))
    L = ["# gap and go five-minute grid: results", ""]
    if bt.DEV:
        L = [f"# {bt.DEV_HEADER}: gap and go five-minute grid on the dev subset, build window only", "",
             f"Universe: {bt.dev_label()}. Exploratory: no rule changes come from these numbers, no finalist is "
             "scored, and the sealed window is never touched.", ""]
    # ---------------- verdict first
    L += ["## Verdict", ""]
    if fin:
        L.append(f"**{len(fin)} finalist(s) passed the build-window selection rule: {', '.join(fin)}.** They were "
                 f"scored once on the sealed window, as variants only; none can replace V0.")
    else:
        L.append("**No cell passed the build-window selection rule, so no finalist was scored on the sealed window "
                 "and the grid's sealed window was not opened.**")
    L += ["",
          f"- **Cells tried:** {ntot}: 128 five-minute gap and go cells (A2) and {nw} VWAP-pullback cells W01–W12 (A3). "
          f"**The W cells were added after exploratory results on the dev subset had been seen, so they are a "
          f"hypothesis prompted by data.** "
          f"**Effective number of independent cells:** {luck['n_eff']} "
          f"(clusters of cells whose daily results correlate above {G.CLUSTER_RHO}); a second estimate from the "
          f"correlation matrix's eigenvalues gives {f(luck['participation_ratio'], 1, False)}.",
          f"- **The luck bar:** with {luck['n_eff']} independent tries and no real edge, the best cell's annual "
          f"Sharpe would be expected to reach about {f(luck['null_luck_eff_annual'], 2, False)} from luck alone over "
          f"{luck['T']} sessions ({f(luck['null_luck_nall_annual'], 2, False)} if all {ntot} were independent). The "
          f"deflated-Sharpe hurdle built from the cells' own spread is {f(luck['sr0_eff_annual'], 2, False)} at the "
          f"effective N and {f(luck['sr0_nall_annual'], 2, False)} at N = {ntot}.",
          f"- **Build window:** {pos} of {ntot} cells averaged more than 0R after costs. V0 (G001): {v0['n']} trades, "
          f"{f(v0['avg_r'], 3)}R a trade, Sharpe {f(v0['sharpe'])}.",
          "- **What helped and what didn't** (median net R across the gap and go cells with each setting): " + helped(res)
          + ". Compare the best cells with the luck bar above before reading anything into them.",
          f"- **Best by Sharpe:** " + "; ".join(f"{k} ({G.label(res[k]['cell'])}) {f(res[k]['sharpe'])}, "
                                                 f"{res[k]['n']} trades, {f(res[k]['avg_r'], 3)}R" for k in best[:3]) + ".",
          f"- **{meta['v0_check']}.**"]
    if sealed:
        for k in fin:
            v = sealed[k]
            ch, (vd, failed) = sealed_checks(v)
            L.append(f"- **Sealed, {k}:** {vd}; {v['n']} trades, {f(v['avg_r'], 3)}R a trade, random-entry "
                     f"percentile {f(v['random_pctl'], 0, False)}, max drawdown {f(v['max_dd'], 1, False)}R. "
                     f"Failed: {', '.join(failed) or 'none'}.")
        if "G001" in sealed:
            s0 = sealed["G001"]
            L.append(f"- **Sealed, V0 alongside:** {s0['n']} trades, {f(s0['avg_r'], 3)}R (the score of record is "
                     f"RESULTS.md).")
    L += ["- **Caveats:** survivorship (today's ≥ $1B list); a short build window; no earnings filter (Schwab's instruments call carries no earnings date, so "
          "overnight holds may include earnings nights); the 10- and 15-minute cells are tabled, not run.", ""]
    # ---------------- plain mechanics
    L += ["## What each gap and go setting means (before any number)", "",
          "Every cell trades the same morning list: today's US stocks worth $1B or more whose last premarket trade "
          "at 09:25 ET is at least $3 and at least 3% above yesterday's close, with at least 20,000 shares traded "
          "since 04:00. Every cell checks every 5 minutes from 10:05 to 15:30 on the last finished 5-minute bar, "
          "buys at the next bar's open, takes one trade per stock per day, and pays 0.05% slippage on each buy and "
          "each stop or time sale (limit sales don't slip). Every gap and go cell requires the price to be above "
          "yesterday's high, above the premarket high and above today's high before the signal bar. The VWAP "
          "pullback cells (W) are described in their own section below.", "",
          "**Exit sets**"] + [f"- {EXIT_WORDS[e]}" for e in G.EXIT_SETS] + [
          "",
          "**Hold**",
          "- **Flat:** whatever is left is sold at 15:51 (the 15:50 bar's open).",
          "- **Overnight:** at 15:50 the rest is kept only if the 15:45 bar closed above the buy price and in the top "
          "quarter of the day's range; the stop stays live to the close; what is left is sold at the next session's "
          "09:30 open (a gap below the stop fills at that open too). Otherwise it is sold at 15:51 as usual. A hold "
          "never crosses the end of a window: the window's last day closes flat.",
          "",
          "**Entry filters**",
          "- **Gap ≥ 3% or ≥ 5%:** both the 09:25 premarket gap and the 09:30 open must clear it.",
          "- **Trend, SMA200:** yesterday's close above the 200-day average close (V0).",
          "- **Trend, SMA50 + regime:** yesterday's close above the 50-day average close, and SPY and QQQ both "
          "trading above their prior close at 10:00 (the last 5-minute close by 10:00). The regime rule is "
          "a design choice.",
          "- **RVOL on:** volume so far today at least twice the 14-session average to the same time of day (V0). "
          "**Off:** no volume check.",
          "- **Resistance on:** the price must also be above the highest daily high of the 60 sessions before today. "
          "**Off:** no such check (V0).",
          "",
          "**Numbers used below.** R = profit or loss ÷ 1R. Sharpe = net Sharpe on daily P&L with 1% of the account "
          "risked per trade, flat days counted, ×√252, risk-free 0. t ≈ Sharpe × √years. Max DD = worst peak-to-low "
          "fall of cumulative R, trades in exit order. Under water = longest run of sessions below the previous "
          "peak. Random pctl = where the cell's average R sits among 200 random-entry averages (same stocks and "
          "days, random signal bar, same stop rule and exits). **Read it with care:** the control only uses days where the "
          "cell fired, so a random bar drawn before the real signal buys ahead of a move the sample guarantees "
          "(`diag_random_timing.py` measures this). A low percentile here can come from that hindsight alone. DSR = deflated Sharpe probability (Bailey and López "
          "de Prado), using the effective number of cells.", ""]
    # ---------------- selection rule
    L += ["## Selection rule (set before the run, A1)",
          f"A finalist needs ≥ {G.MIN_BUILD_TRADES} build trades, net average R > 0, DSR ≥ {G.DSR_MIN} and its one-step "
          f"neighbors' median average R > 0; at most the top {G.TOP_K} by DSR go to the sealed window.", "",
          f"Cells meeting it: {len(meta['eligible'])} ({', '.join(meta['eligible']) or 'none'}).", ""]
    # ---------------- context
    L += [f"## Build window {meta['start']} to {meta['end']}", "",
          f"{meta['gap_days']} ticker-days opened ≥ 3% above the prior close; {meta['candidates']} made the 09:25 list "
          f"with full warm-up; the SPY+QQQ regime was on for {meta['regime_days_ok']} of those ticker-days. "
          f"Buy-and-hold Sharpe over the same {meta['sessions']} sessions: SPY {f(meta['bh_spy'])}; equal-weight "
          f"basket of the listed gap tickers {f(meta['bh_basket'])}.", "",
          "### By setting (median across the cells with that setting)", ""]
    for part, opts, names in (
            ("exit", tuple(G.EXIT_SETS), {"_title": "exit set", "R": "R swing-trail", "P": "P EMA-trail", "V": "V wide-targets",
                                          "E": "E end of day"}),
            ("hold", G.HOLDS, {"_title": "hold"}),
            ("gap", G.GAPS, {"_title": "gap", 3.0: "≥ 3%", 5.0: "≥ 5%"}),
            ("trend", G.TRENDS, {"_title": "trend", "sma200": "SMA200", "sma50_regime": "SMA50 + regime"}),
            ("rvol", G.RVOLS, {"_title": "RVOL ≥ 2×"}),
            ("res", G.RESISTS, {"_title": "60-session resistance"})):
        L += part_table(gap_and_go_only(res), part, opts, names) + [""]
    L += ["### Exit set × hold (median avg R across the 16 cells in each box; timeframe tabled)", ""] + heat(gap_and_go_only(res)) + [""]
    L += ["### All 128 gap and go cells, build window", "",
          "| id | exit | hold | gap | trend | RVOL | res | trades | avg R | win | Sharpe | t | max DD R | under water | "
          "random pctl | DSR | neighbors' median R | finalist rule |",
          "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    L += [cell_row(k, res[k]) for k in sorted(gap_and_go_only(res))] + [""]
    W = w_only(res)
    if W:
        L += ["## VWAP pullback (W01–W12, amendment A3)", "",
              "**Added after exploratory dev-subset results were seen.** These 12 cells are a data-prompted hypothesis "
              "(buy a pullback to VWAP instead of a breakout); they are not gap and go and can't replace V0.", "",
              "**How W trades (before any number).** Same morning list, costs, one trade per stock per day, and "
              "10:05–15:30 signal window as gap and go. Yesterday's close must be above the 200-day average close, and the "
              "price must be above either (a) yesterday's high or (b) the highest daily high of the 60 sessions before "
              "today. The entry: the previous 5-minute bar closed above session VWAP (the volume-weighted average "
              "price since 09:30); the signal bar dips to or below VWAP (computed through that bar) and closes above "
              "it. Buy at the next bar's open. No premarket-high, high-of-day or volume check. The starting stop is "
              "1% below the signal bar's low; 1R is the buy minus that stop. The random-entry control uses random "
              "bars with the same stop rule (that bar's low × 0.99).", "",
              "**Exits**"] + [f"- {W_EXIT_WORDS[e]}" for e in G.W_EXITS] + [
              "- **Holds:** flat at 15:51, or the A1 overnight rule.", "",
              "| id | daily filter | exit | hold | trades | avg R | win | Sharpe | t | max DD R | under water | "
              "random pctl | DSR (eff N) | DSR (N = all) | neighbors' median R | finalist rule |",
              "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
        L += [w_row(k, W[k]) for k in sorted(W)] + [""]
        L += ["### W vs gap and go by exit and hold (medians across cells)", "",
              "gap and go has 16 cells per exit and hold; W has 2 (the two daily filters). P and V are gap and go-only, VW is "
              "W-only.", ""] + w_vs_gap_and_go(res) + [""]
    # ---------------- finalists and mix
    if fin:
        L += ["## Finalists", "", "| id | settings | build trades | build avg R | build Sharpe | DSR | sealed trades | "
              "sealed avg R | sealed Sharpe | sealed random pctl | sealed max DD | §6 verdict |",
              "|---|---|---|---|---|---|---|---|---|---|---|---|"]
        for k in fin:
            b = res[k]
            s = sealed.get(k) if sealed else None
            vd = sealed_checks(s)[1][0] if s else "not scored"
            L.append(f"| {k} | {G.label(b['cell'])} | {b['n']} | {f(b['avg_r'], 3)} | {f(b['sharpe'])} | {f(b['dsr'], 2, False)} | "
                     + (f"{s['n']} | {f(s['avg_r'], 3)} | {f(s['sharpe'])} | {f(s['random_pctl'], 0, False)} | "
                        f"{f(s['max_dd'], 1, False)} | {vd} |" if s else "| | | | | |"))
        L += ["", "### Mix value (each finalist with V0, 50/50 of daily P&L)", "",
              "| finalist | window | correlation with V0 | finalist Sharpe | V0 Sharpe | 50/50 mix Sharpe |",
              "|---|---|---|---|---|---|"]
        for k in fin:
            for tag, r in (("build", res), ("sealed", sealed)):
                if r and k in r and "G001" in r:
                    m = G.mix_value(r[k]["daily_r"], r["G001"]["daily_r"])
                    L.append(f"| {k} | {tag} | {f(m['rho'])} | {f(m['sharpe_a'])} | {f(m['sharpe_b'])} | {f(m['sharpe_mix'])} |")
        L.append("")
    else:
        L += ["## Mix value", "No finalists, so there is no finalist-plus-V0 mix to report. Best-by-Sharpe cells "
              "against V0 on the build window, for information only:", "",
              "| cell | correlation with V0 | cell Sharpe | V0 Sharpe | 50/50 mix Sharpe |", "|---|---|---|---|---|"]
        for k in best[:3]:
            m = G.mix_value(res[k]["daily_r"], v0["daily_r"])
            L.append(f"| {k} | {f(m['rho'])} | {f(m['sharpe_a'])} | {f(m['sharpe_b'])} | {f(m['sharpe_mix'])} |")
        L.append("")
    # ---------------- tabled and design choices
    L += ["## Tabled, not run (A2)",
          "- 10-minute and 15-minute cells (256 of A1's 384), resampled from the 5-minute bars.",
          "- An extra run on native 10/15-minute bars.",
          "None of their data was pulled. They don't count toward N; running them later needs a new amendment that "
          f"counts the {ntot} cells already tried.", "",
          "## Design choices in this run",
          "- **P and V legs:** each third is its own order: two resting limits and one EMA-trailed third, all under "
          "the starting stop, which never moves. The EMA exit is a 5-minute close "
          "below the 21-bar EMA of regular-hours closes (carried over from earlier sessions), filled at the next "
          "bar's open. A bar that reaches the stop and an unfilled target counts as a stop (ambiguous count kept).",
          "- **Overnight:** the 15:45 bar's close must be above the buy and in the top 25% of the day's regular-hours "
          "range so far; the stop stays live to 16:00 and is not simulated in after-hours trading.",
          "- **Gap ≥ 5%:** applied to both the 09:25 list gap and the 09:30 open (D3).",
          "- **Same candidates in every cell:** warm-up needs (200 daily sessions, 14 five-minute sessions) are "
          "applied to every cell, so cells differ only in their rules.",
          "- **Random control per cell:** 200 seeded draws per ticker-day, with the cell's own stop rule, exits and "
          "hold; seeds match V0's, so G001's 200 draws are the first 200 of RESULTS.md's 500.",
          f"- **Effective N:** average-linkage clustering on 1 − correlation of daily P&L, merging while clusters "
          f"correlate above {G.CLUSTER_RHO}; cells with no trades count as one cluster. DSR is also shown in out/ with "
          f"N = {ntot} (`dsr_nall`).", ""]
    (bt.OUT / "DEV_GRID_RESULTS.md" if bt.DEV else bt.HERE / "GRID_RESULTS.md").write_text("\n".join(L))
