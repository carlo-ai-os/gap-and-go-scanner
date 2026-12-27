# Swing gap-up backtest: rules

A separate study on daily bars: buy large gap-ups at the open and hold for days or weeks. The rules are fixed before any result is looked at. A later change is an amendment, listed at the bottom with its reason. "*Design choice*" marks a number that could have been set another way.

## 1. The question
Does buying a stock that opens at least 8% above its prior close make money on daily bars when it is traded mechanically, and is it better than buying the same stocks on random days?

## 2. Data
- **Bars:** Schwab daily price history, as far back as Schwab serves it, cached in `backtest/swing/data/daily/`. Split-adjusted, not dividend-adjusted.
- **Universe:** `data/universe.csv` (market cap ≥ $1B on the day it was built), plus SPY for the benchmark. SPY is not traded.
- **Known biases, stated, not fixed:**
  - **Survivorship.** Names delisted, acquired or shrunk below $1B are missing. This probably flatters every long result.
  - **Market cap.** No historical caps, so many names were far smaller in the early years.
  - **Catalyst.** News and earnings are not checked.
  - **Price on adjusted bars.** The $3 rule is applied to split-adjusted prices, which drops the early years of names that later split a lot.
- **Bad bars:** a bar with any price ≤ 0, high < low, or an open or close outside [low, high] by more than 0.5% is dropped before anything is computed, and counted. Such bars are data errors and would make fake gaps or fake stop hits.

## 3. Signal (everything known at 09:30 on the gap day, day 0)
All five must hold:
1. open ≥ 1.08 × the prior session's close
2. open > the prior session's high
3. open > the 200-day SMA, using the 200 closes before day 0
4. open > $3
5. at least 200 prior bars

"Prior session" = the previous bar in the symbol's own cleaned series.

## 4. Entry, stop and exits
- **Entry:** day 0's open, plus slippage.
- **Stop:** day 0's low × 0.99, which never moves. Day 0's low is final only at the close, so the stop is armed from day 1's open. **1R = entry fill − stop.**
  - On day k ≥ 1, if the open is at or below the stop, the fill is that open; else if the low reaches the stop, the fill is the stop. Both minus slippage.
  - A live trader knows 1R only at day 0's close, so sizing by risk at 09:30 isn't possible. That is why section 7 also reports equal-dollar results.
- **Three exits, all with the stop above, all reported:**
  - **X1, 8-EMA trail:** at each close from day 0 on, if the close is below the 8-day EMA of closes, sell at the next session's open. Sell at day 60's close at the latest.
  - **X2, hold weeks:** sell at day 20's close.
  - **X3, quick:** sell at day 5's close.
  - The stop is checked before that day's close exit.
- **8-EMA:** α = 2/9, seeded with the mean of the symbol's first 8 closes.
- **Data or window end:** a trade still open is sold at the last close in the window, flagged and counted, so every bar a trade touches stays inside its own window.
- **Overlap:** every signal is taken, including a new signal in a name already held.

## 5. Costs
- **0.10% per side** on every fill. Gap opens are wide, so this is twice the 5-minute study's 0.05%.
- **Stress row:** 0.20% per side, reported, not a pass rule. Commission $0.

## 6. Windows and the seal
- **Build:** the first bar Schwab gives to 2018-12-31.
- **Sealed:** signals from 2019-01-01 to `SEALED_END` in `swing_bt.py`. Earlier bars are read only as history. Opened **once**, for all three exits together.
- **Guard in code:** `swing_bt.py` cuts every frame at the end of the build window unless `--final` is passed. `--final` writes a line to `out/sealed_open.log` before any sealed bar is loaded and refuses a second open.

## 7. Reporting (`RESULTS_SWING.md`)
Per exit, at 0.10% and 0.20% per side:
- trades, average net R and net %, win rate, a 95% range for the mean, gross R;
- max drawdown and the longest time under water;
- net daily Sharpe (√252, risk-free rate 0, flat days included), on an R basis (1% risk per trade, booked at exit) and equal-dollar, marked to market. *Design choice:* the R basis books weeks of P&L on one day, which distorts Sharpe for long holds; the equal-dollar series doesn't;
- buy-and-hold Sharpe over the same sessions for SPY and an equal-weight basket of the universe;
- a per-year table, open positions and capital in use at `PLAY_USD` per position;
- the random-control percentile (section 9), the result without the best ticker, data depth and drops.

## 8. Diagnostics (never a rule)
- by ADR(20) at entry (the mean of high/low − 1 over the 20 sessions before day 0): under 4%, 4 to 8%, over 8%;
- with gaps over 50% removed;
- exit-reason counts.

## 9. Random control
For each real trade, draw one random day in the **same symbol and calendar year** that is not a signal day and passes rules 4 and 5 of section 3. Enter at that day's open, stop 1% below that day's low, same exit and costs. The mean over all trades is one sample; 500 samples. Report where the real mean falls. It answers "is the gap day better than any other day in the same stocks and years?"

## 10. Pass rules (judged on the SEALED window only, per exit)
1. **≥ 30 trades.**
2. **Average net result > 0** at 0.10% per side.
3. **Random control ≥ 96.7th percentile.** The 90th percentile with a 3-way Bonferroni haircut (100 − 10/3), because three exits are tried on the same signals.
4. **Max drawdown ≤ `DD_CAP_USD`** in cumulative realized P&L at `PLAY_USD` per position, every signal taken. The defaults ($10,000 at $5,000 per position) are examples: 10% of a $100,000 account. Set your own.
5. **Still positive without the best ticker.**
6. **Positive in at least half the calendar years** that have a trade.

## 11. Variant ledger
Three exits on one signal = 3 variants, all reported. Any idea from the build diagnostics is a hypothesis for a later window.

## Amendments

### A1: clean-data screen, holds in market sessions, % as the binding metric
Added after a first build run was looked at and before the sealed window was opened.

**A1.1 Clean-data screen.** A signal is kept only if every item holds. The same screen applies to every control day.
1. **Liquidity:** average daily dollar volume over the 20 bars before day 0 is at least $5M. Nominal dollars, so the screen is strictest in the early years.
2. **Real range:** day 0 and the prior bar each have high > low. A bar with one price all day is a quote, not a tradeable gap.
3. **Few flat bars:** none of the 20 bars before day 0 has high = low.
4. **Fresh prior bar:** no more than 4 calendar days before day 0 (a weekend plus one holiday). Anything older measures the gap against a stale close.
5. **No holes in the lookback:** no two consecutive bars among the 200 before day 0 are more than 10 calendar days apart. A longer hole is missing data.
6. **No dropped bars nearby:** no bar dropped as bad within the 20 bars before day 0.
7. **Suspect adjustments out:** a name with any bar ≤ 0 is excluded entirely. A price at or below zero is a sign of subtractive back-adjustment, which makes every earlier % move unreliable. An adjustment that never reaches zero can't be detected; results from 2010 on are reported as a check.

**A1.2 Holds in NYSE sessions.** "Day k" is the k-th NYSE session after day 0, not the symbol's k-th bar.
- **Calendar:** SPY's own dates from 1993-01-29. Before that, the weekdays on which at least half as many names have a bar as on that month's busiest date.
- **Exits:** at the close of the symbol's first bar on or after the target session. A trade with a missing bar during the hold is flagged and counted.

**A1.3 Weekend bars** are dropped as bad bars and counted.

**A1.4 The binding metric is net % per trade, equal dollars.** Pass rules 2, 3, 5 and 6 are judged on net %, not R. *Reason:* 1R depends on day 0's low, known only at the close. A gap day that never trades far below its open gets a tiny 1R, so a small % gain becomes many R and dominates the average. Equal-dollar % needs no R at 09:30 and is what an account earns. R stays as a secondary column.

**A1.5 Reporting.** Net % leads. Survivorship is reported as "not measured on this data". A 2010-on row and the flagged-hold count are shown.
