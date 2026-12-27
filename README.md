# Gap and Go Scanner

A US stock scanner in Python. It does three things on every trading day:

1. **Before the open** it lists the stocks gapping up in premarket trading.
2. **During the day** it sends one alert when a stock on that list passes all six "gap and go" filters.
3. **After the close** it scores the day's alerts, so you can see whether they would have made money.

It also includes a backtest that uses the same filters and exits as the live scanner.

**Alerts only.** Nothing here places, changes or cancels an order. **This is not financial advice.** Trading can lose money. The default rules are a common public strategy used as an example, not a recommendation, and nothing here claims that they are profitable.

## The six filters
"Gap and go" means buying a stock that opened well above the prior close and keeps going up. All six must hold on the last closed 5-minute bar, between 10:05 and 15:30 New York time:

| ID | Filter | Default |
|---|---|---|
| D1 | Price is above the prior day's high | |
| D2 | The prior close is above its long-term average | 200-day SMA |
| D3 | The 09:30 open is above the prior close (the gap) | at least 3% |
| I1 | Price is above the premarket high (04:00 to 09:29) | |
| I2 | Price is at a new high of the day, not counting the current bar | |
| I3 | Volume so far today vs the same time of day over the last 14 full sessions | at least 2 times |

A stock gets at most one alert a day. An alert looks like this:

```
🟢 XYZ  BUY ~$110.00
🛑 Stop $99.00  (LOD $100.00 −1%)  ·  1R $11.00
📦 45 sh $5K (risk $495)  ·  90 sh $10K (risk $990)

🎯 Swing-trail exits
⅓ at $118.25 (0.75R)
stop → breakeven at $121.00 (1R)

🎯 EMA-trail exits
⅓ at $121.00 (+1R)
⅓ at $132.00 (+2R)
⅓ trails the 21-EMA

📊 Gap +4.0%  ·  RVOL 2.5×
PMH 105.00  ·  HOD 109.00
Gap and go alert #1 · 10:05 ET · no order placed
```

`1R` is the distance from the price to the stop, so a trade that makes `+1R` earned what it risked. `LOD` and `HOD` are the low and high of the day, `PMH` is the premarket high, and `RVOL` is relative volume.

### The catalyst line (optional)
With an [Exa](https://exa.ai) key, each alert gets one more line that says why the stock is moving, with a link to the source:

```
why: raised its full-year outlook after quarterly results · src: https://example.com/article
```

Only pages from the last 3 days count. When there is no recent news about the company, the line reads `why: no stock-specific news found`. It is a tag: it never blocks, ranks or sizes an alert. If Exa is slow or fails, the alert goes out without it.

To turn it on, put `EXA_API_KEY` in `.env`, then try it with `python catalyst.py NVDA`. In our tests Exa charged half a cent per alert, or 1.2 cents when a second search was needed. The details are in [`docs/CATALYST_LINE.md`](docs/CATALYST_LINE.md).

## Requirements
- **Python 3.9 or newer.**
- **macOS or Linux.** The scanner uses Unix file locks. The scheduler and the desktop notifications are macOS only; on Linux, use cron and Telegram.
- **A Schwab brokerage account and an approved app** in the [Schwab developer portal](https://developer.schwab.com). Approval can take a few days. The scanner only reads quotes and price history.
- **A Telegram bot (optional).** Without one, alerts appear as macOS notifications.
- **An Exa API key (optional).** It adds the catalyst line to alerts.

## Install
```bash
git clone https://github.com/carlo-ai-os/gap-and-go-scanner.git gap_and_go_scanner
cd gap_and_go_scanner
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## Configure
```bash
cp .env.example .env
chmod 600 .env
```

Fill in `.env`:

| Variable | What it is |
|---|---|
| `SCHWAB_API_KEY`, `SCHWAB_APP_SECRET` | From your app in the Schwab developer portal |
| `SCHWAB_CALLBACK_URL` | Must match the callback URL registered for the app exactly |
| `SCHWAB_TOKEN_PATH` | Where the login token is kept (default: `token.json` in this folder) |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | Optional: your bot and the chat to send to |
| `EXA_API_KEY` | Optional: turns on the catalyst line |

Variables already set in your environment win over the file. `.env` and the token file are ignored by git. Never commit them.

Then log in to Schwab:

```bash
python schwab_client.py --login
```

Open the link it prints, log in and press Allow. The browser lands on a 127.0.0.1 page that shows an error. That is expected: copy the page's full address and paste it into the terminal.

**A Schwab login lasts 7 days.** The scanner warns you from day 5 and pauses at day 7. To renew, run the same command again.

## Run
```bash
python run.py --test-telegram               # send one test message
python catalyst.py NVDA                     # try the catalyst line on one ticker (needs an Exa key)
python universe.py                          # build the stock list (run.py also does this weekly)
python run.py --dry-run                     # live data now, prints instead of sending
python run.py --at "2026-10-26 10:35"       # replay a past New York time, prints only
python run.py --task scanner_a --dry-run    # force one task
python run.py                               # live: do whatever is due now
```

`run.py` looks at the New York clock and does what is due, so call it every 5 minutes. On weekends and NYSE holidays it exits at once.

| New York time | Task | What it does |
|---|---|---|
| from 07:00 | `universe.py` | Rebuilds the stock list weekly: US common stocks worth $1B or more, without rarely traded share classes |
| 08:00 to 09:29 | `scanner_a.py` | Finds gappers: up 3% or more, $3 or more, at least 20,000 premarket shares. Sends the list at 09:00 and 09:25 |
| 10:05 to 15:30 | `scanner_b.py` | Checks the six filters on those gappers and sends the alerts |
| 16:30 to 20:00 | `score_eod.py` | Scores the day's alerts and sends the daily summary |

On 13:00 early closes the last entry is 12:30, positions are treated as closed at 12:51, and scoring starts at 13:30.

A replay only works as far back as Schwab keeps 5-minute bars, which is several months. It never sends a message or touches live files.

### Schedule it on macOS
The files in `launchd/` are templates. `__PYTHON__` stands for your Python and `__INSTALL_DIR__` for this folder. The scheduler job converts New York hours to your Mac's clock, then writes and loads the scanner job for you. Run this from the project folder with the virtual environment active:

```bash
mkdir -p logs ~/Library/LaunchAgents
for job in com.example.gap-scanner-schedule com.example.schwab-login-reminder; do
  sed -e "s|__PYTHON__|$(which python)|" -e "s|__INSTALL_DIR__|$PWD|" "launchd/$job.plist" > ~/Library/LaunchAgents/$job.plist
  launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/$job.plist
done
```

`com.example.schwab-login-reminder` is optional. Once a week it sends a login link; you finish with `reauth_finish.py`, as the message explains. It runs at the hour in the file, in your Mac's local time.

```bash
launchctl print gui/$(id -u)/com.example.gap-scanner             # status
python schedule.py --print                                       # the local run times
launchctl bootout gui/$(id -u)/com.example.gap-scanner-schedule  # stop both jobs
launchctl bootout gui/$(id -u)/com.example.gap-scanner
```

If macOS blocks a job from reading a protected folder such as Documents, keep the project somewhere else in your home folder.

To use your own label instead of `com.example`, change it in the file names, inside the files and in `schedule.py`.

### Schedule it on Linux
Call `run.py` every 5 minutes on weekdays with cron. It does nothing outside its working hours:

```
*/5 * * * 1-5  cd /path/to/gap_and_go_scanner && .venv/bin/python run.py
```

## Run the tests
```bash
pip install -r requirements-dev.txt
python -m pytest tests backtest/swing/tests -q
```

The tests use hand-built bars and synthetic data. They need no network, no Schwab login, no Telegram bot and no Exa key. The daily bars in `tests/fixtures/` are made up; `make_fixtures.py` there writes them.

## Change the rule set
Every threshold is in `config.py`, with the reason for its value next to it. The live scanner, the scorer and the main backtest all read the same values.

| To change | Edit in `config.py` |
|---|---|
| Which stocks are scanned | `UNIVERSE_MIN_MARKET_CAP`, `GAP_MIN_PCT`, `MIN_PRICE`, `PM_MIN_VOLUME` |
| The filters | `D2_SMA_DAYS`, `D3_MIN_GAP_PCT`, `I3_RVOL_MIN`, `I3_RVOL_LOOKBACK` |
| The entry window | `EARLIEST_ENTRY`, `LATEST_ENTRY`, `FORCE_CLOSE` |
| Exits | `STOP_LOD_PCT`, `PARTIAL_R`, `PARTIAL_FRACTION`, `BREAKEVEN_R` |
| Position size lines | `REFERENCE_ACCOUNT_USD`, `PLAY_SIZES_USD`, `RISK_PER_TRADE_PCT`, `MAX_POSITION_PCT` |
| The catalyst line | `CATALYST_ENABLED`, `CATALYST_WINDOW_DAYS`, `CATALYST_TIMEOUT_SECONDS`, `CATALYST_MAX_WORDS`, `CATALYST_RESULTS` |
| Live warning limits | `BACKTEST_WORST_DD_R`, `EMA_TRAIL_WORST_DD_R` |

The account size, position sizes and warning limits are example values. Set your own.

To add or replace a filter, edit `evaluate()` in `gap_and_go.py`. Each filter is a small function that returns whether it passed, its value and the reason. The scanner and the backtest both call `evaluate()`, so they stay in step.

## How alerts are scored
`score_eod.py` replays each alert on the day's 5-minute bars with two sets of exits, and adds one row per set to `data/alerts.csv`:

- **Swing-trail:** stop 1% under the low of the day. Sell a third at +0.75R, move the stop to break-even at +1R, then trail it under 5-minute swing lows.
- **EMA-trail:** stop 1% under the lower of the premarket high and the low of the day. Sell a third at +1R and a third at +2R. Sell the rest after a 5-minute close below the 21-bar average.

Both close everything at 15:51 and include 0.05% slippage on each market fill. Each alert is also compared with 500 random entries in the same stock on the same day. After 30 scored alerts, a weekly check warns you if the alerts do worse than random entries, or if losses go past your limit.

## Health checks
Silence should mean "no setup", never "the scanner is broken". The scanner sends a `FAILED` message when a task crashes, too many quotes are missing or stale, bars are missing for a liquid stock, an alert can't be scored, or the Schwab login has run out. The same problem is reported at most once an hour. The run log is `logs/run.log`.

High-impact US economic events, from the free ForexFactory calendar, appear as a tag on alerts. A tag never blocks an alert.

## Backtest
```bash
python universe.py                               # the stock list, if you don't have one yet
python backtest/pull.py                          # download and cache Schwab bars (can take hours)
python backtest/run_v0.py --build-only           # the default rules on the build window
python backtest/run_grid.py --build-only         # 140 variants on the build window
python backtest/run_v0.py --final                # score the sealed window, once
```

The rules are in [`backtest/RULES.md`](backtest/RULES.md); read them first. They split the data into a build window you can study and a sealed window you may open once. Set the window dates in `backtest/bt.py` and `backtest/pull.py` to months that Schwab still has.

`backtest/swing/` is a separate study on daily bars: buying large gaps and holding for days or weeks. Its rules are in [`RULES_SWING.md`](backtest/swing/RULES_SWING.md). No market data or results are included in this repository.

Known limits: the stock list is today's list, so failed companies are missing and results look better than they should. Schwab keeps only months of 5-minute history, so a backtest covers one market period.

## Project layout
| Path | What it is |
|---|---|
| `run.py` | Entry point: decides what is due and runs it |
| `config.py` | Every threshold |
| `gap_and_go.py` | Filters, stops, position size and the exit simulator |
| `universe.py`, `scanner_a.py`, `scanner_b.py`, `score_eod.py` | The four daily tasks |
| `schwab_client.py`, `schwab_data.py` | Schwab login and data |
| `reauth_reminder.py`, `reauth_finish.py` | The weekly login link |
| `catalyst.py` | The optional catalyst line |
| `notify.py`, `health.py` | Messages and health checks |
| `market_calendar.py`, `econ_calendar.py` | NYSE sessions and economic events |
| `schedule.py`, `launchd/` | macOS scheduling |
| `backtest/`, `tests/`, `docs/` | Backtests, tests and plans |

The scanner writes to `data/` and `logs/`, which git ignores. `market_calendar.py` lists NYSE holidays by year. When a year is missing, the scanner reports it instead of guessing.

## FAQ

### Do I need a Schwab API token?
Yes. All quotes and price history come from the Schwab API, so the scanner cannot run without it. You need three things:

1. **A Schwab brokerage account.**
2. **An approved app** in the [Schwab developer portal](https://developer.schwab.com), which gives you an app key and an app secret. Approval can take a few days.
3. **A login token.** Run `python schwab_client.py --login` once to create it. It lasts 7 days, then you log in again.

The tests are the exception: they run on made-up data and need no Schwab account.

### Do I need an Exa key?
No, it is optional. Without one, the scanner works the same and alerts have no `why:` line. A key adds a line that says why the stock is moving, with a source link. Exa charges for each lookup: in our tests, half a cent to 1.2 cents per alert.

### What else does it depend on?
- **Python 3.9 or newer**, on macOS or Linux. Windows is not supported, because the scanner uses Unix file locks.
- **Python packages**, installed by `pip install -r requirements.txt`: `schwab-py` (pinned to one version, because the login code relies on it), `authlib`, `httpx`, `pandas`, `numpy`, `requests`, `python-dotenv` and `tzdata`. Running the tests also needs `pytest`, from `requirements-dev.txt`.
- **Two free public data feeds**, with no account or key: the NASDAQ Trader symbol lists (to build the stock universe) and the ForexFactory weekly calendar (for the economic news tag).
- **Telegram (optional).** A bot token and chat ID send alerts to your phone. Without them, alerts appear as macOS notifications, so on Linux you need Telegram to see alerts.
- **Exa (optional).** A key adds the catalyst line to alerts.
- **macOS `launchd` or Linux `cron` (optional)**, to run the scanner on a schedule.

### Does it place trades?
No. It only reads quotes, price history and instrument details. There is no order code in the project.

### Does it cost anything to run?
The scanner is free, and the two public feeds are free. The optional catalyst line is paid: see "Do I need an Exa key?". Check Schwab's own terms for its account and API.

### Can I use another broker or data provider?
Not yet. The filters work on plain pandas tables, so a different provider can replace `schwab_data.py`, but only the Schwab version is written.

## Roadmap
- **Check the catalyst line's accuracy (planned):** replay past alerts and measure how often the linked page supports the line. See [`docs/CATALYST_LINE.md`](docs/CATALYST_LINE.md).
- **Other data sources:** the filters work on plain pandas tables, so another data provider can replace `schwab_data.py`.
- **Rule sets as files:** load a named rule set instead of editing `config.py`.

**Done:**
- **Catalyst line:** one line on each alert saying why the stock is moving, with a source link, using the Exa search API. See [`docs/CATALYST_LINE.md`](docs/CATALYST_LINE.md).

## License
MIT. See [`LICENSE`](LICENSE).
