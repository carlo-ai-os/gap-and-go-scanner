# The grid: entries × exits × hold

The full definition of the variant grid in `RULES.md` A1, narrowed to 5-minute bars by A2 and extended by the 12 VWAP cells of A3. `run_grid.py` runs it and `grid_report.py` writes `GRID_RESULTS.md`. V0 is one cell of the grid (G001).

## The grid (128 five-minute cells)
| Part | Options |
|---|---|
| Exit set | **R** swing-trail (V0) · **P** EMA-trail: stop 1% below the lower of the premarket high and the low of day, a third at +1R, a third at +2R, the last third on a 21-EMA trail · **V** wide targets: as P, with the partials at 1.3R and 3.0R · **E** end of day only (the baseline) |
| Hold | flat at 15:51 · overnight |
| Gap | ≥ 3% · ≥ 5% |
| Trend filter | prior close above the 200-day SMA (V0) · prior close above the 50-day SMA, plus SPY and QQQ both above their prior close at 10:00 (*design choice* for the market regime) |
| RVOL | ≥ 2× (V0) · off |
| 60-session resistance | off (V0) · the signal price must be above the highest daily high of the 60 sessions before today |

4 × 2 × 2 × 2 × 2 × 2 = 128. The universe, price ≥ $3, cap ≥ $1B, premarket volume ≥ 20K, D1, I1, I2, the entry window, costs and the 1% risk are the same in every cell.

## Other bar sizes (tabled, not run)
10- and 15-minute cells would be resampled from the same 5-minute bars, so every timeframe covers the same days and a timeframe difference can't be a date-range difference. The swing lows, the 21-EMA and RVOL would use the cell's own bars, the first signal would be the first bar closing at or after 10:05, and the 15:51 exit would use the open of the bar that contains 15:51.

## Overnight hold
- At 15:50, keep what is left of the position only if it is above entry and the 15:45 bar closes in the top 25% of the day's range. Otherwise close at 15:51 as usual. *Design choice:* a losing day trade never becomes a swing trade, and 25% defines a strong close.
- A held position keeps its stop until the close. It is sold at the next session's 09:30 open; a gap below the stop fills at the open.
- With exit set E, the whole position is held.
- A hold never crosses the end of a window.

## Windows and selection
1. **V0 first**, exactly per `RULES.md`.
2. **The grid on the build window only.** All cells are reported.
3. **Finalists, by the rule in A1.** The effective number of independent cells is estimated by clustering the cells on their daily P&L correlation. The neighbor check changes one setting at a time.
4. **Finalists are scored on the sealed window once**, next to V0, as variants.
5. **A finalist that also passes section 6 of `RULES.md`** becomes a hypothesis for a forward window on live alerts.

## Reporting
Every cell reports the items in A1. On top of that:
- one table per setting with the median net R across the cells for each option, and a heat map of exit set × hold;
- the daily P&L correlation and combined Sharpe of each finalist with V0;
- the verdict first, in plain words: what helped, how many cells were tried, the effective N, how good the best cell would look from luck alone, and the caveats.

The V0 cell must reproduce `run_v0.py`'s build trades exactly; the report states whether it does.
