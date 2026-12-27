# The catalyst line

**Status: built, off until you add an Exa key.** The code is in `catalyst.py`; `scanner_b.py` adds the line to the alert.

## What it adds
One extra line on each gap and go alert that says why the stock is moving, with a link to the source:

```
why: raised its full-year outlook after quarterly results · src: https://example.com/article
```

When Exa answers but there is no recent news about the company itself:

```
why: no stock-specific news found
```

The economic-calendar tag is separate. It covers market-wide events; this line is about the one stock.

## Turn it on
1. Get a key at [exa.ai](https://exa.ai).
2. Put it in `.env` as `EXA_API_KEY=...`, or set it in your environment.
3. Try it on one ticker: `python catalyst.py NVDA`. This prints the line and what Exa charged.

To turn it off again, remove the key or set `CATALYST_ENABLED = False` in `config.py`. Without a key, alerts look exactly as they did before.

## How it works
1. **Ask.** One call to Exa's [answer endpoint](https://exa.ai/docs/reference/answer) with the company name, the ticker and the dates. It returns a short reason, the page it came from, and whether the reason is a real event. A price move, a chart level or an opinion on the valuation does not count as an event.
2. **Check.** The answer endpoint has no date filter, so the code checks the source itself. The page must be one of the answer's own citations and have a publication date inside the window.
3. **Fall back.** If the answer names an event but its page fails that check, one search limited to the same window runs. The first headline that names both the company and an event becomes the reason.
4. **Write the line** in the fixed layout. A reason longer than 15 words is cut.

The company name comes from the stock list that `universe.py` builds. Without a list, only the ticker is used, which is less precise. You can give the name yourself: `python catalyst.py NVDA "NVIDIA"`.

## Rules it follows
- **No reason without a link.** If there is no source, the line says that no news was found.
- **A tag, never a filter.** It cannot block, rank or size an alert.
- **An alert waits 8 seconds at most.** Alerts found in the same check are looked up at the same time, so several alerts wait no longer than one.
- **A failure never stops an alert.** On a timeout, a bad key, a rate limit or a broken reply, the alert goes out without the line, and the run adds one line to `logs/run.log`.
- **The key stays private.** It is never printed or logged.

## Settings
All in `config.py`:

| Setting | Default | What it does |
|---|---|---|
| `CATALYST_ENABLED` | `True` | Turns the line on when a key is set |
| `CATALYST_WINDOW_DAYS` | 3 | How many calendar days back a source may be |
| `CATALYST_TIMEOUT_SECONDS` | 8 | The longest an alert may wait |
| `CATALYST_MAX_WORDS` | 15 | The longest reason |
| `CATALYST_RESULTS` | 5 | Results to ask for in the fallback search |

## Cost
In our test calls in December 2026, Exa reported $0.005 for an answer and $0.007 for a fallback search. An alert therefore costs half a cent, or 1.2 cents when the fallback runs. Only alerts use it, not every stock on the gapper list. Exa can change its prices; `python catalyst.py TICKER` shows the current cost.

## Known limits
- The reason is written by a language model from the pages it found. It is usually the main story, but it can pick a smaller one when several came out at once. Open the link before you rely on it.
- The code checks the source's date and that it was cited. It does not check that the page supports every word.
- After a long weekend, Friday's news is more than 3 days old on Tuesday. Raise `CATALYST_WINDOW_DAYS` if you want it counted.
- Replays (`run.py --at`) leave the line out, because a search today would not show what was known then.
- macOS notifications are too short to show it. You need Telegram to see it.

## Still planned
- **Measure the accuracy.** Replay past alerts and check by hand, on about 30 of them: is the link about the right stock, and does the page support the line? Each live alert already keeps its line in the day's state file, `data/state_<date>.json`.
- **Labels.** A short closed list, such as earnings, guidance, merger and contract, so that alerts can be grouped later.

## Not in scope
Trading on the line, sentiment scores, and using it in a backtest.
