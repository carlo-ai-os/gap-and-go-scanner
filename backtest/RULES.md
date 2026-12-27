# Backtest rules: gap and go alerts

These rules are fixed before any result is looked at. If you change one, add it under "Amendments" with a date, the reason, and what you had already seen. Never change a rule after the sealed window (section 3) has been opened.

The window dates below are the defaults in `bt.py` and `pull.py`. Schwab keeps only the most recent months of 5-minute bars, so move the dates forward for a new study.

"*Design choice*" marks a number that could reasonably have been set another way. The reason follows it.

## 1. The question
Does a gap and go alert make money after costs on US stocks worth $1B or more? The trade is entered at the open of the next 5-minute bar and managed with the `swing-trail` exits. This spec is called V0.

- **Gap list:** gap ≥ 3% vs the prior close, price ≥ $3, market cap ≥ $1B, premarket volume ≥ 20K shares, all judged at 09:25 ET.
- **Entry checks (all six):**
  - D1: price above the prior day's high.
  - D2: prior close above the 200-day SMA.
  - D3: the 09:30 open is ≥ 3% above the prior close.
  - I1: price above the premarket high (04:00 to 09:29 ET).
  - I2: price above the regular-hours high so far, not counting the current bar.
  - I3: volume so far today is ≥ 2× the 14-session average to the same time of day.
- **Timing:** signals only on bars closing 10:05 to 15:30 ET. One alert per ticker per day.
- **Exits (`swing-trail`):**
  - The stop starts 1% below the regular-hours low of day, measured through the signal bar. One unit of risk (1R) = entry − stop.
  - Sell a third at entry + 0.75R and move the stop to entry × 0.99.
  - At entry + 1R the stop moves to entry.
  - After that, trail the stop under 5-minute swing lows. A swing low is a bar whose low is below the 2 bars on each side, and it counts only once the second bar after it has closed.
  - The stop only moves up. Whatever is left is sold at 15:51 ET.
  - *Design choice:* the 0.75R sale is a resting limit order, so it fills whenever a bar's high reaches the level.
  - *Design choice:* 15:51 falls inside the 15:50 bar, so the time exit fills at that bar's open, the last price known before 15:51.
  - Stop moves count from the bar after the one that triggers them.
- **Baseline, not a candidate:** the same entry and starting stop with no partial, no break-even and no trail, held to 15:51. It is reported next to the main result and can never replace it.
- The backtest and `score_eod.py` call **one shared exit function** (`gap_and_go.simulate_exits`), and the thresholds come from `config.py`. If a number here differs from `config.py`, treat it as a bug.

## 2. Data
- Schwab 5-minute bars with extended hours (never `need_extended_hours_data=False`), and daily bars far enough back for the 200-day SMA.
- Gap days come from the daily bars (daily open ≥ 3% above the prior close, which D3 needs anyway). 5-minute bars are pulled only for symbols with a gap day.
- Universe: today's ≥ $1B list from `universe.py`. **Known caveat, survivorship bias:** stocks that fell below $1B or were delisted since the window started are missing, which probably flatters the result. It is reported, not fixed.
- Missing warm-up (fewer than 14 prior sessions, or no 200-day SMA): **drop the candidate** and count the drop. Never fill in a zero.

## 3. Windows
- **Build:** 2026-04-09 to 2026-08-31.
- **Sealed:** 2026-09-01 to the last full trading day before the run. It is opened **exactly once**, after the build verdict is written to `RESULTS.md`. The code logs the open in `out/sealed_open.log` and refuses a second one.
- Nothing is tuned, chosen or fixed on sealed data. If the sealed run turns up a code bug, log the fix and the rerun, and say so in the verdict.
- V0 is one fixed spec with nothing to select, so its sealed window is opened whatever the build verdict is.

## 4. Costs
- **Slippage 0.05% per side** on the entry, stop exits and the 15:51 exit. The 0.75R sale is a resting limit and doesn't slip. If a bar opens below the stop, the fill is that bar's open minus slippage.
- **Commission $0** (Schwab online US stock trades). SEC and FINRA sale fees are a few thousandths of a percent, well inside the slippage allowance, so they are not modelled separately.
- **Stress row:** everything rerun at 0.10% per side. Reported, not a pass rule.
- R before costs is reported separately, worked out from unslipped prices.

## 5. No look-ahead
- Decide on a closed 5-minute bar and enter at the next bar's open. The stop can be hit from the entry bar onward.
- Daily filters use only data up to the prior close. The I3 baseline uses only the 14 prior sessions.
- **Ambiguous bars:** when one bar covers both the stop and an unfilled target, count the stop first and report how many there were.

## 6. Pass rules (all must hold, on the SEALED window)
1. **At least 30 trades.** Fewer gives the verdict NOT ENOUGH TRADES, which is not a pass. Never stretch the window or pool it with build data to get there.
2. **Average R > 0 after costs** at 0.05% per side.
3. **Beats random entries.** The control uses the same ticker-days as the real trades, a random signal bar closing between 10:05 and 15:30 ET, entry at the next open, the stop 1% below the low of day at that time, and the same exits and costs. It is drawn 500 times. **Pass = at or above the 90th percentile.** *Design choice:* beating the middle is a coin flip; the 90th percentile leaves a 1-in-10 chance of passing by luck, about as tight as 30 trades can support. If a random bar can't make a valid stop (entry at or below the stop), it is redrawn.
4. **Max drawdown ≤ 10R** (net cumulative R, peak to low, trades ordered by exit time). *Design choice:* at 1% risk per trade, 10R is a 10% hit to the account.
5. **Not one ticker's result.** Drop every trade in the ticker with the highest total R: average R must still be > 0.

**Also reported, not pass rules:** win rate; build-window results; the hold-to-15:51 baseline; the stress row; a 95% range for average R, saying so when it includes zero; the smallest average R that 30 trades could reliably detect; the ambiguous-bar count; how often the 10% position cap would have shrunk real risk below 1%; and days with more than 5 alerts, with the result if only the first 5 were taken.

## 7. Variant ledger
- Every other run (a different gap, another exit set, an overnight hold) gets an ID, its settings, a date and its results. Failed and abandoned runs are listed too.
- A variant is always reported as a variant, along with the total number tried. **It can't replace V0 on the sealed window.** A promising variant becomes a hypothesis for a new sealed window.
- The baseline and the stress row are not variants and don't add to the count.

## 8. Method checks
| Check | Where |
|---|---|
| No same-bar look-ahead | section 5 |
| Costs on every market fill, results before and after costs | section 4 |
| Ambiguous bars counted against the trade | section 5 |
| Results in R; the position cap's effect reported | section 6 |
| Missing values dropped, never filled | section 2 |
| Every ticker-day logged with its outcome and reason | `out/v0_<window>_candidates.csv` |
| Time split, confidence range and power stated | sections 3 and 6 |
| No tuning on small groups | section 7 |
| Random entries as the benchmark; an index can't stand in for same-day entry timing | section 6, rule 3 |

## 9. Output: `backtest/RESULTS.md`
Plain words; any needed term is explained the first time it is used. **The verdict comes first:** PASS, FAIL or NOT ENOUGH TRADES, each failed rule named, and the confidence range in the same line. Then the pass rules with their numbers, the build results, the other reported items, the variant ledger and the caveats.

## 10. Live kill rules (alert log, after ≥ 30 scored alerts)
`score_eod.py` scores each live alert and its random-entry control on the same ticker-day. It reports a tripped rule if either happens:
- the average R of the last 30 alerts is below the random-entry control's average on those same days, or
- the drawdown in net R since the first alert goes past the worst drawdown in your backtest (`BACKTEST_WORST_DD_R` and `EMA_TRAIL_WORST_DD_R` in `config.py`).

Alerts are only alerts, so nothing halts automatically.

## Amendments
### A1: the variant grid
Tests every combination of the entry and exit options instead of one exit set. Exact definitions: `GRID_PLAN.md`. V0 is unchanged and runs first.
- **Options:** exit set R (swing-trail), P (EMA-trail), V (wide targets) or E (end of day only) × hold flat at 15:51 or overnight × gap ≥ 3% or ≥ 5% × trend filter 200-day SMA, or 50-day SMA plus SPY and QQQ above their prior close at 10:00 × RVOL ≥ 2× or off × 60-session resistance off or on × bar size 5, 10 or 15 minutes.
- **Overnight hold:** at 15:50 keep the remainder only if it is above entry and the 15:45 bar closes in the top 25% of the day's range. The stop stays. Exit at the next session's 09:30 open; a gap below the stop fills at that open. There is no earnings exclusion unless Schwab carries an earnings date (`pull.py --stage probe` checks).
- **Selection, on the build window only:** a finalist needs ≥ 30 build trades, net average R > 0, a deflated Sharpe probability ≥ 0.90 with N = the effective number of independent cells, and a median net average R > 0 across its one-step neighbors. At most the top 5 by deflated Sharpe. Finalists are scored on the sealed window once, next to V0, as variants only.
- **Reporting:** every cell shows net Sharpe on daily P&L including flat days (1% risk per trade, √252, risk-free rate 0), t ≈ Sharpe × √years, max drawdown in R, longest time under water, buy-and-hold Sharpe (SPY and an equal-weight basket of the gap tickers), and its random-entry percentile (200 draws).

### A2: 5-minute bars only
Narrows A1 to the **128 five-minute cells**, G001 to G128. The 10- and 15-minute cells are tabled, not run, and don't count toward N. Running them later needs a new amendment that counts the 128 cells already tried.

### A3: VWAP pullback entry (cells W01 to W12)
A different entry on the same morning list: buy a dip to VWAP instead of a breakout. **Disclosure:** this was added after exploratory results on a small dev subset had been seen, so it is a hypothesis prompted by data and is reported that way. It is not gap and go.
- **Daily filter:** prior close above the 200-day SMA, plus either (a) price above the prior day's high or (b) price above the 60-session high.
- **Entry W:** the previous 5-minute bar closed above session VWAP; the signal bar's low is at or below VWAP (computed through that bar) and its close is above VWAP. Buy at the next bar's open. No I1, I2 or RVOL check. Same 10:05 to 15:30 window.
- **Stop:** the signal bar's low × 0.99. 1R = entry − that stop.
- **Exits:** VW (sell everything at the next open after a 5-minute close below VWAP, with the hard stop as above), R (swing-trail management on this stop) or E (hard stop only). Holds: flat or overnight.
- **Count:** 2 filters × 3 exits × 2 holds = 12 cells. The ledger total is 140 variants, and the luck bar is reported at N = 140 and at the effective N. The random control uses random bars with the same stop rule.
- **Selection:** the A1 finalist rule. A W finalist can never replace V0.

### A4: a fairer random-entry control (diagnostic only)
The rule 3 control draws random bars only on days when the setup fired. Those days later broke out, so a random bar drawn before the real signal buys ahead of a move the sample already guarantees. **Disclosure:** added after results were seen. Rule 3 stays the official test; A4 changes no verdict and no selection.
- **Primary control:** draws come from all of a cell's candidate days, not only the days it fired. A candidate day is on the 09:25 list, has full warm-up and passes the cell's day-level filters (gap and trend; for W, the 200-day SMA and an open gap ≥ 3%). On each day, one random signal bar closing 10:05 to 15:30, with the cell's own stop rule, exits, hold and costs. The draw never looks at the real signal bar. 200 seeded draws.
- **Secondary control:** on the days the cell fired, random bars at or after the real signal bar only.
- **Binding:** A4 can count toward a pass only on a future window, named before that window is opened.

### A5: near-VWAP pullback (cells N01 to N24, diagnostic only)
Asks whether the W entry needs an actual touch of VWAP. **Disclosure:** written after A3 and A4 results were seen.
- **Near entry, tolerance p:** as W, but the signal bar's low may sit up to p% above VWAP: low ≤ VWAP × (1 + p/100). p = 0 is the A3 touch rule. Tolerances: 0.2% and 0.5%.
- **Everything else is A3.** 2 tolerances × 2 filters × 3 exits × 2 holds = 24 cells. W01 to W12 are rerun beside them and must reproduce `out/grid_build_cells.csv` exactly, or no report is written.
- **Window:** build only. If a near cell meets the finalist rule, the sealed window still stays shut; name a new future window for it.

### A6: open-window premarket-high break (cells P01 to P04 and O01 to O04, diagnostic only)
Every earlier test starts at 10:05. This one looks at the first 15 minutes. Build window only.
- **Entry P:** the first regular-hours 5-minute bar ending 09:35, 09:40 or 09:45 that closes above the premarket high. Buy at the next bar's open.
- **Control entry O:** buy at the 09:35 open on the same list, with no premarket-high condition. It answers "does the break add anything over buying the open?"
- **Day filter:** none, or the 09:30 open is above the highest daily high of the prior 252 sessions (fewer than 252 prior sessions = not eligible). No SMA, RVOL or high-of-day check.
- **Stop:** the signal bar's low × 0.99. **Exits:** VW or E, flat at 15:51.
- **Count:** 2 entries × 2 filters × 2 exits = 8 cells. No random control, because rule 3 draws 10:05 to 15:30, which doesn't fit an entry at the open; O is the control.

### A7: the real test of A6, on TradeStation history
The 8 cells of A6 exactly as written, on older bars you supply yourself (`ts_prep.py` converts them, `open_window_ts.py` runs them). Deflated Sharpe N = 8.
- **Windows:** build = 2024; sealed = 2025, opened once.
- **Premarket on TradeStation starts 06:00 ET** (Schwab: 04:00), so the premarket high and volume cover 06:00 to 09:30 here.
- **Gates before any result is opened:** (a) compare TradeStation and Schwab 5-minute bars on overlapping days for at least 5 names; the median close difference should be ≤ 0.1%; (b) every name covers both windows, or is listed in `DROP` with the reason.
- **Finalists, on 2024 only:** the A1 rule, with neighbors = cells differing in one of entry, filter or exit, plus **net R ≥ 2 × max drawdown**. Only P cells can be finalists.
- **Pass on 2025:** rules 1, 2 and 5 of section 6 as written. Rule 3 becomes: average R beats the matching O cell. Rule 4 becomes: net R ≥ 2 × max drawdown. *Design choice:* with many hundreds of trades a year, a fixed 10R cap would fail a real edge on ordinary swings, so the cap scales with the profit.
- **Caveat:** if you pick names from today's market caps, survivorship flatters the older years.
