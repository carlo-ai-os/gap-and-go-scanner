"""Writes RESULTS_SWING.md (RULES_SWING.md §7 + A1.5): the build page from out/build_summary.json, and the
"Sealed window (opened once)" section from out/sealed_summary.json (`report.py --sealed` re-renders, never recomputes)."""
from __future__ import annotations

import datetime as dt
import math

import swing_bt as SB

PLAY, CAP = f"${SB.PLAY_USD:,}", f"${SB.DD_CAP_USD:,}"     # shown in the headings; set in swing_bt.py
NAMES = {"X1": "8-EMA trail", "X2": "hold weeks (20 sessions)", "X3": "quick (5 sessions)"}
SCREEN_WORDS = {"adv": "avg dollar volume (20 prior bars) < $5M", "range": "day 0 or prior bar has high = low",
                "flat20": "a high = low bar among the 20 prior", "prior_fresh": "prior bar > 4 calendar days back",
                "holes200": "a > 10-day hole in the 200 prior bars", "dropped20": "a dropped bad bar within 20 bars",
                "adj_suspect": "name has a bar ≤ 0 (subtractive adjustment)"}


def f(x, d=3, sign=True):
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return "n/a"
    if isinstance(x, float) and math.isinf(x):
        return "inf"
    return f"{x:+.{d}f}" if sign else f"{x:.{d}f}"


def usd(x):
    return f"${x:,.0f}" if x >= 0 else f"−${-x:,.0f}"


def yn(v):
    return "yes" if v else "NO"


def tables(s: dict, H: str = "##", sealed: bool = False) -> list:
    """The result tables shared by the build page and the sealed section."""
    ex, st, sc = s["exits"], s["stress"], s["screen"]
    L = []
    a = L.append
    a(f"{H} Headline: net % per trade (binding, A1.4)")
    a("")
    a(f"| exit | trades | avg net % | 95% range | median % | win % | control median % | control pctl (pass ≥ 96.7) | max DD at {PLAY}/play (cap {CAP}) | Sharpe, equal-$ |")
    a("|---|---|---|---|---|---|---|---|---|---|")
    for x in SB.EXITS:
        e = ex[x]
        lo, hi = e["ci95_pct"]
        inc = " (includes 0)" if lo <= 0 <= hi else ""
        a(f"| {x} {NAMES[x]} | {e['trades']:,} | {f(e['avg_pct'], 2)}% | {f(lo, 2)} to {f(hi, 2)}%{inc} | {f(e['median_pct'], 2)}% | {e['win']:.1f} | "
          f"{f(e['ctrl_median_pct'], 2)}% | {e['ctrl_pctl_pct']:.1f} | {usd(e['max_dd_usd'])} | {f(e['sharpe_mtm'], 2)} |")
    a("")
    a("Control 90th / 96.7th percentiles of the 500 mean net %: " + "; ".join(
        f"{x} {f(ex[x]['ctrl_p90_pct'], 2)}% / {f(ex[x]['ctrl_p967_pct'], 2)}%" for x in SB.EXITS) + ". "
      "Trades with an empty same-year control pool (left out of the control means, kept in the real mean): " + "; ".join(f"{x} {ex[x].get('ctrl_empty_pools', 0)}" for x in SB.EXITS) + ". "
      "Flagged holds (a missing bar during the hold, next bar used): " + "; ".join(f"{x} {ex[x]['flagged_holds']:,}" for x in SB.EXITS) + ".")
    a("")
    a(f"{H} Secondary: R (not binding)")
    a("")
    a("**Why R misleads here:** 1R = what we paid − (gap day's low − 1%), and the gap day's low is known only at the close. A gap day that never trades much below the open gets a tiny 1R, so a small % gain becomes many R, and the R average weights those trades several times over. Equal-dollar % needs no R at 09:30 and is what the account earns.")
    a("")
    a("| exit | avg R | 95% range | median R | control pctl on R | share of total R from trades with 1R < 2% | avg R, 1R ≥ 2% only |")
    a("|---|---|---|---|---|---|---|")
    for x in SB.EXITS:
        e, d = ex[x], ex[x]["diag"]
        lo, hi = e["ci95"]
        a(f"| {x} | {f(e['avg_r'])} | {f(lo)} to {f(hi)} | {f(e['median_r'])} | {e['ctrl_pctl']:.1f} | {d['risk_pct']['share_of_total_r_from_below_2']:.0f}% | {f(d['risk>=2']['avg_r'])} |")
    a("")
    a(f"Median 1R = {ex['X1']['diag']['risk_pct']['median']:.2f}% of entry (minimum {ex['X1']['diag']['risk_pct']['min']:.2f}% by construction); {ex['X1']['diag']['risk_pct']['share_below_2']:.1f}% of trades have 1R < 2%.")
    a("")
    a(f"{H} Sharpe, net, daily P&L incl. flat days, √252, risk-free 0, on NYSE sessions")
    a("")
    a("| series | Sharpe | t ≈ Sharpe × √years | longest under water (sessions) |")
    a("|---|---|---|---|")
    for x in SB.EXITS:
        e = ex[x]
        a(f"| {x} equal-dollar, marked to market | {f(e['sharpe_mtm'], 2)} | {f(e['t_mtm'], 1)} | {e['under_water_usd_sessions']:,} |")
    for x in SB.EXITS:
        e = ex[x]
        a(f"| {x} R basis (1% risk, booked at exit; secondary) | {f(e['sharpe_r'], 2)} | {f(e['t_r'], 1)} | {e['under_water_sessions']:,} |")
    yrs = s["sessions"] / 252
    b = s["bh_ew"]
    a(f"| Buy-and-hold equal-weight universe, screened name-days only (A1.1 screen; {b['start']} → {b['end']}) | {f(b['sharpe'], 2)} | {f(b['sharpe'] * math.sqrt(yrs), 1)} | |")
    if "bh_spy" in s:
        bs, be = s["bh_spy"], s["bh_ew_spy_years"]
        y2 = (dt.date.fromisoformat(bs["end"]) - dt.date.fromisoformat(bs["start"])).days / 365.25
        a(f"| Buy-and-hold SPY ({bs['start']} → {bs['end']}) | {f(bs['sharpe'], 2)} | {f(bs['sharpe'] * math.sqrt(y2), 1)} | |")
        a(f"| Buy-and-hold equal-weight universe, screened name-days, SPY's years | {f(be['sharpe'], 2)} | {f(be['sharpe'] * math.sqrt(y2), 1)} | |")
        a("")
        a("Strategies over SPY's years (equal-dollar Sharpe): " + "; ".join(
            f"{x} {f(s['spy_years'][x]['sharpe_mtm'], 2)} ({s['spy_years'][x]['trades']:,} trades)" for x in SB.EXITS) + ".")
        a("")
        a(f"**Survivorship: not measured on this data** (A1.5). The screened equal-weight basket of today's survivors shows {f(be['cagr'], 1)}% a year vs SPY {f(bs['cagr'], 1)}% (price only); unscreened it shows {f(s['bh_ew_spy_years_raw']['cagr'], 0)}% a year, from back-adjusted near-zero prices. "
          "Schwab's back-adjustment distorts old prices in ways that can't all be detected, so neither gap can be read as the survivorship effect. Every long result here is probably flattered by it.")
    a("")
    a(f"{H} Per year (net % per trade)")
    a("")
    years = sorted({y for x in SB.EXITS for y in ex[x]["per_year"]})
    a("| year | trades | " + " | ".join(f"{x} avg % | {x} sum % | {x} win %" for x in SB.EXITS) + " |")
    a("|---|---|" + "---|---|---|" * len(SB.EXITS))
    for y in years:
        row = [str(y), str(ex["X1"]["per_year"].get(y, {}).get("trades", 0))]
        for x in SB.EXITS:
            v = ex[x]["per_year"].get(y)
            row += [f(v["avg_pct"], 2), f(v["sum_pct"], 1), f"{v['win']:.0f}"] if v else ["", "", ""]
        a("| " + " | ".join(row) + " |")
    a("")
    a("Years with a positive sum of net %: " + "; ".join(f"{x} {ex[x]['years_positive_pct']} of {ex[x]['years_traded']}" for x in SB.EXITS) +
      ". (On R: " + "; ".join(f"{x} {ex[x]['years_positive']}" for x in SB.EXITS) + ".)")
    a("")
    a(f"{H} Overlap and capital in use (every signal taken, {PLAY} per play)")
    a("")
    a(f"| exit | open positions, mean | max | capital in use, mean | max | total net P&L at {PLAY}/play | avg sessions held |")
    a("|---|---|---|---|---|---|---|")
    for x in SB.EXITS:
        e = ex[x]
        a(f"| {x} | {e['open_mean']:.1f} | {e['open_max']} | {usd(e['capital_mean_usd'])} | {usd(e['capital_max_usd'])} | {usd(e['sum_usd'])} | {e['avg_held_sessions']:.1f} |")
    a("")
    a(f"{H} Without the best ticker")
    a("")
    a("| exit | best ticker on % (its total %) | trades left | avg net % left | best ticker on R (its total R) | avg R left |")
    a("|---|---|---|---|---|---|")
    for x in SB.EXITS:
        e = ex[x]
        a(f"| {x} | {e['best_ticker_pct']} ({f(e['best_ticker_sum_pct'], 1)}%) | {e['trades_wo_best_pct']:,} | {f(e['avg_pct_wo_best'], 2)}% | {e['best_ticker']} ({f(e['best_ticker_sum_r'], 1)}) | {f(e['avg_r_wo_best'])} |")
    a("")
    a(f"{H} Stress: 0.20% per side")
    a("")
    a(f"| exit | avg net % | win % | max DD at {PLAY}/play | Sharpe (equal-$) | avg R |")
    a("|---|---|---|---|---|---|")
    for x in SB.EXITS:
        e = st[x]
        a(f"| {x} | {f(e['avg_pct'], 2)}% | {e['win']:.1f} | {usd(e['max_dd_usd'])} | {f(e['sharpe_mtm'], 2)} | {f(e['avg_r'])} |")
    a("")
    a(f"{H} Exit reasons")
    a("")
    a("| exit | stop | time | ema | window_end | data_end |")
    a("|---|---|---|---|---|---|")
    for x in SB.EXITS:
        r = ex[x]["reasons"]
        a(f"| {x} | " + " | ".join(f"{r.get(k, 0):,}" for k in ["stop", "time", "ema", "window_end", "data_end"]) + " |")
    a("")
    a(f"{H} Diagnostics ({'reported, ' if sealed else 'build only; '}never a rule, never promoted, RULES_SWING.md §8)")
    a("")
    a("| exit | cut | trades | avg net % | win % | avg R |")
    a("|---|---|---|---|---|---|")
    cuts = [("adr<4", "ADR(20) < 4%"), ("adr4-8", "ADR 4–8%"), ("adr>8", "ADR > 8%"), ("gap<=50", "gaps ≤ 50% only"),
            ("pre2010", "entries before 2010"), ("2010_on", "entries 2010 on (back-adjustment check, A1.5)"),
            ("unflagged_holds", "no missing bar during the hold"), ("risk<2", "1R < 2% of entry"), ("risk>=2", "1R ≥ 2% of entry")]
    for x in SB.EXITS:
        d = ex[x]["diag"]
        for k, w in cuts:
            v = d[k]
            a(f"| {x} | {w} | {v['trades']:,} | {f(v['avg_pct'], 2)}% | {f(v['win'], 1, False)} | {f(v['avg_r'])} |")
    a("")
    a(f"{H} " + ("Pass rules: BINDING (sealed window)" if sealed else "Pass rules applied to the build window (informational; they bind only on the sealed window)"))
    a("")
    a(f"A1.4 rules (binding): 1 ≥ 30 trades · 2 avg net % > 0 · 3 % control ≥ 96.7th pctl · 4 max DD ≤ {CAP} at {PLAY}/play · 5 avg net % > 0 without the best ticker · 6 sum of net % > 0 in ≥ half the years.")
    a("")
    a("| exit | 1 | 2 | 3 | 4 | 5 | 6 | all | original R rules 2/3/5/6 (secondary) |")
    a("|---|---|---|---|---|---|---|---|---|")
    for x in SB.EXITS:
        p, q = ex[x]["pass"], ex[x]["pass_r_secondary"]
        a(f"| {x} | {yn(p['1_trades'])} | {yn(p['2_avg_pct'])} | {yn(p['3_random_pct'])} | {yn(p['4_dd_usd'])} | {yn(p['5_wo_best_pct'])} | {yn(p['6_half_years_pct'])} | **{yn(p['all'])}** | "
          f"{yn(q['2_avg_r'])}/{yn(q['3_random_r'])}/{yn(q['5_wo_best_r'])}/{yn(q['6_half_years_r'])} |")
    a("")
    return L


def write(s: dict):
    ex, st, dp, sc = s["exits"], s["stress"], s["depth"], s["screen"]
    L = []
    a = L.append
    a("# Swing gap-up backtest: BUILD window results (amendment A1)")
    a("")
    a(f"**Build window only: {s['start']} → {s['end']}** ({s['sessions']:,} NYSE sessions, {ex['X1']['years']:.1f} years). "
      f"Nothing in this section was computed on the sealed window ({SB.SEALED_START} → {SB.SEALED_END}). Sealed results, once opened: last section. "
      "Rules: `RULES_SWING.md` with **amendment A1** (clean-data screen, holds in NYSE sessions, net % per trade binding). "
      f"Written by `swing_bt.py` {dt.datetime.now(SB.ET):%Y-%m-%d %H:%M} ET.")
    a("")
    a("## What is being tested (plain words)")
    a("- **The setup:** a stock opens at least 8% above yesterday's close, above yesterday's high, above its 200-day average (of the 200 closes before today), and above $3, with at least 200 days of history. We buy at that morning's open (+0.10% slippage). No news filter and no historical market-cap filter: neither can be checked on old data.")
    a("- **Clean-data screen (A1.1):** the stock must have traded at least $5M a day over the last 20 days, have real price ranges (no high = low quote-only days) on the gap day, the day before, and the 20 days before, have yesterday's bar no more than 4 calendar days back, no hole over 10 days in its last 200 bars, no dropped bad bar in the last 20, and no sign of Schwab's subtractive price adjustment (any price ≤ 0 in its history).")
    a("- **The stop (all three exits):** 1% under the gap day's low. It is set at the gap day's close and works from the next morning. If a later day opens below it, we sell at that open; otherwise at the stop.")
    a("- **X1 \"8-EMA trail\":** hold while the stock closes above its 8-day exponential average. The first close below it, sell at the next morning's open. Sell after 60 NYSE sessions at the latest.")
    a("- **X2 \"hold weeks\":** sell at the close 20 NYSE sessions after the gap day, unless stopped first.")
    a("- **X3 \"quick\":** sell at the close 5 NYSE sessions after the gap day, unless stopped first.")
    a("- **Days are NYSE sessions (A1.2).** If the stock has no bar on the exit session, its next bar is used and the trade is flagged.")
    a("- **The number that decides (A1.4): net % return per trade, equal dollars per trade.** R (profit ÷ stop distance) is shown second only; see why below.")
    a("- **Random control:** for every real trade, a random ordinary day (not a gap signal, passing the same screen) in the same stock and the same year: buy that open, stop 1% under that day's low, same exit and costs. 500 rounds. The percentile says how often the real gap trades beat \"buying these stocks on a random day\", on net %.")
    a("- **Buy-and-hold:** SPY, and an equal-weight basket of the universe names, counting only name-days that pass the same A1.1 screen as the trades (unscreened, back-adjusted near-zero prices compound to nonsense), close to close, prices only (no dividends).")
    a("- **Costs:** 0.10% per side on every fill; a 0.20% stress row below.")
    a("")
    a("## Data depth and the screen")
    a(f"- Schwab daily bars in `data/daily/`: {dp['ok']:,} of {dp['universe']:,} names ok, {len(dp['empty'])} empty, {len(dp['error'])} errors. Schwab's floor is **1985-01-02**; SPY starts {dp['spy_first']}.")
    a(f"- {dp['pre2019_names']:,} names have bars before 2019; {dp['build_names_with_200_bars']:,} have more than 200 build bars. Median first bar {dp['median_first']}. First bar by era: " +
      "; ".join(f"{k}: {v:,}" for k, v in dp["first_bar_by_era"].items()) + ".")
    a(f"- Bad bars dropped in the build window (§2 + weekend bars, A1.3): {s['bad_bars_dropped']:,}. Names with a bar ≤ 0 (excluded whole, A1.1.7): {dp['adj_suspect_names']}.")
    a(f"- **Screen:** {sc['raw_signals']:,} gap signals pass §3; **{sc['kept']:,} pass the A1.1 screen** and are traded. Signals failing each item (one signal can fail several):")
    a("")
    a("| screen item | signals failing |")
    a("|---|---|")
    for k, v in sc["fail_each"].items():
        a(f"| {SCREEN_WORDS[k]} | {v:,} |")
    a("")
    L.extend(tables(s))
    a("## Caveats")
    a("- **No catalyst filter, no historical market cap:** gaps with and without news are pooled, and names that were small at the time are included.")
    a("- **Survivorship:** only names still listed and ≥ $1B on the day the universe file was built; not measured (above).")
    a("- **Undetectable back-adjustment**: a subtractive adjustment that never takes a price to zero can inflate old % moves; the 2010-on row is the check.")
    a("- **The screen uses day 0's range** (high > low), known only at the close, as the stop already does. It removes quote-only days, not trading outcomes.")
    a("- **The $5M dollar-volume floor is nominal**, so it is strictest in the 1980s–90s.")
    a("- **Every signal is taken**, so capital in use can be far above one account's size on busy days; see the overlap table.")
    a("")
    a("Files: `out/build_summary.json`, `out/build_trades_X1.csv` / `X2` / `X3`, `out/build_control_means.json`.")
    SB.RESULTS.write_text("\n".join(L) + "\n")


SEALED_H = "## Sealed window (opened once)"
RULE_WORDS = {"1_trades": "1. at least 30 trades", "2_avg_pct": "2. average net % > 0",
              "3_random_pct": "3. random control (net %) at or above the 96.7th percentile (90th with the 3-way Bonferroni haircut: 100 − 10/3)",
              "4_dd_usd": f"4. max drawdown ≤ {CAP} at {PLAY} per play", "5_wo_best_pct": "5. average net % > 0 without the best ticker",
              "6_half_years_pct": "6. sum of net % > 0 in at least half the calendar years"}


def rule_value(e: dict, k: str) -> str:
    return {"1_trades": f"{e['trades']:,} trades",
            "2_avg_pct": f"{f(e['avg_pct'], 2)}%",
            "3_random_pct": f"percentile {e['ctrl_pctl_pct']:.1f} (control median {f(e['ctrl_median_pct'], 2)}%, 96.7th {f(e['ctrl_p967_pct'], 2)}%; empty pools {e.get('ctrl_empty_pools', 0)})",
            "4_dd_usd": usd(e["max_dd_usd"]),
            "5_wo_best_pct": f"{f(e['avg_pct_wo_best'], 2)}% without {e['best_ticker_pct']}",
            "6_half_years_pct": f"{e['years_positive_pct']} of {e['years_traded']} years"}[k]


def sealed_lines(s: dict, opened: str) -> list:
    ex = s["exits"]
    L = []
    a = L.append
    a(SEALED_H)
    a("")
    a(f"**Opened once, {opened}**, by `swing_bt.py --final` (logged in `out/sealed_open.log` before any sealed bar was loaded). "
      f"Window {s['start']} → {s['end']} ({s['sessions']:,} NYSE sessions), all three exits together, rules as amended by A1 "
      "(RULES_SWING.md). Earlier bars were read only as SMA/EMA/screen history. "
      f"Gap signals passing §3: {s['screen']['raw_signals']:,}; passing the A1.1 screen and traded: {s['screen']['kept']:,}. Bad bars dropped: {s['bad_bars_dropped']:,}.")
    a("")
    a("### Verdict (binding, A1.4)")
    a("")
    for x in SB.EXITS:
        e, p = ex[x], ex[x]["pass"]
        fails = [k.split("_")[0] for k in RULE_WORDS if not p[k]]
        a(f"- **{x} {NAMES[x]}: {'PASS' if p['all'] else 'FAIL'}**" + (f" (fails rule {', '.join(fails)})" if fails else " (all six rules hold)"))
    a("")
    a("| rule | " + " | ".join(f"{x}" for x in SB.EXITS) + " |")
    a("|---|" + "---|" * len(SB.EXITS))
    for k, w in RULE_WORDS.items():
        a(f"| {w} | " + " | ".join(f"{'pass' if ex[x]['pass'][k] else 'FAIL'}: {rule_value(ex[x], k)}" for x in SB.EXITS) + " |")
    a("")
    a("Three exits were tested on one signal, so rule 3 uses the 96.7th percentile, not the 90th (3-way Bonferroni, RULES_SWING.md §10.3). "
      "Original R rules (secondary, not binding) 2/3/5/6: " + "; ".join(
          f"{x} " + "/".join(yn(v) for k, v in ex[x]["pass_r_secondary"].items() if k != "all") for x in SB.EXITS) + ".")
    a("")
    L.extend(tables(s, "###", sealed=True))
    return L


def opened_at() -> str:
    lines = SB.SEALED_LOG.read_text().splitlines() if SB.SEALED_LOG.exists() else []
    hits = [l.split("\t")[0] for l in lines if l.split("\t")[1:2] == ["SWING_SEALED"]]
    return hits[0] if hits else "(no SWING_SEALED line found)"


def write_sealed(s: dict):
    """Append (or replace) the sealed section at the end of RESULTS_SWING.md; the build page stays."""
    page = SB.RESULTS.read_text() if SB.RESULTS.exists() else "# Swing gap-up backtest\n"
    if SEALED_H in page:
        page = page[:page.index(SEALED_H)].rstrip() + "\n"
    note = "> **The sealed window has been opened once; its results are in the last section, \"Sealed window (opened once)\".**"
    if note not in page:
        first, _, rest = page.partition("\n")
        page = first + "\n\n" + note + "\n" + rest
    SB.RESULTS.write_text(page.rstrip() + "\n\n" + "\n".join(sealed_lines(s, opened_at())) + "\n")


def load_summary(tag: str) -> dict:
    import json
    return json.loads((SB.OUT / f"{tag}_summary.json").read_text())


if __name__ == "__main__":
    import sys
    if "--sealed" in sys.argv:
        write_sealed(load_summary("sealed"))     # re-render only; never recomputes
    else:
        write(load_summary("build"))
