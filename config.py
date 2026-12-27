"""Every threshold the scanner uses, each with the reason for its value.

This file holds the default rule set. The engine reads its numbers from here, so changing a
rule means changing a value in this file (see README, "Change the rule set"). The backtest
imports the same values, so live alerts and backtests always follow the same rules.
"""
import shlex
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
LOGS = HERE / "logs"
CACHE = DATA / "cache"
ENV_FILE = HERE / ".env"


def load_env() -> None:
    """Read .env in the project folder, if there is one. Variables already set in the environment win."""
    from dotenv import load_dotenv
    load_dotenv(ENV_FILE, override=False)


def shell_command(script: str, *args: str) -> str:
    """A command to paste into a terminal: this folder, this Python, one of our scripts. `args` are used as given."""
    return " ".join([f"cd {shlex.quote(str(HERE))} && {shlex.quote(sys.executable)} {script}", *args])


# ----------------------------------------------------------------- Schwab
SCHWAB_MIN_SECONDS_BETWEEN_CALLS = 0.55   # Schwab allows about 120 requests a minute; 0.55 s keeps us under 110
SCHWAB_RETRY_BACKOFF = (2, 4, 8)          # seconds to wait before retrying a 429, a 5xx or a transport error
QUOTE_MIN_COVERAGE = 0.95                 # fewer quotes back than this share of the universe -> FAILED
QUOTE_MAX_NOT_TODAY = 0.50                # more than this share of quotes not stamped today -> FAILED. Kept loose
                                          # because illiquid names may have no premarket prints
QUOTE_BATCH = 500                         # quotes per request
INSTRUMENT_BATCH = 200                    # get_instruments batch; smaller than quotes to stay inside URL limits
RVOL_HISTORY_CALENDAR_DAYS = 30           # 30 calendar days of 5-min bars cover the 14 prior sessions I3 needs
DAILY_HISTORY_CALENDAR_DAYS = 420         # about 290 sessions, enough for the 200-day SMA (D2) plus holidays

# ----------------------------------------------------------------- universe
UNIVERSE_MIN_MARKET_CAP = 1_000_000_000   # US common stocks of $1B and up: liquid enough to trade a gap
UNIVERSE_MAX_NO_CAP = 0.02                # a normal build misses under 1% of market caps; above 2% keep last week's file
UNIVERSE_MIN_BATCH_RETURN = 0.90          # an instruments batch returning < 90% of its symbols is a shortfall
UNIVERSE_MIN_SESSION_SHARE = 0.90         # the weekly build drops a name whose daily bars cover < 90% of the last
                                          # UNIVERSE_THIN_WINDOW_SESSIONS sessions AND whose median daily volume is
                                          # < PM_MIN_VOLUME: mostly thin class shares with no prior-day bar on most days.
                                          # No bars = unknown, KEPT. Sessions = the union of dates across the cached
                                          # names (no calendar call). Judged on data/cache/daily; the only calls are the
                                          # bounded refresh of last build's drops (UNIVERSE_THIN_REFRESH_MAX)
UNIVERSE_MAX_THIN_DROP = 0.02             # more thin-history drops than 2% of kept names looks like a data problem
                                          # -> drop none, keep last week's file, FAILED
UNIVERSE_THIN_WINDOW_SESSIONS = 60        # coverage is judged on the last 60 sessions only, so a name that trades
                                          # normally for about 3 months comes back at the next weekly build
UNIVERSE_REFRESH_MAX_FAILS = 3            # refresh circuit breaker: stop after 3 consecutive failures
UNIVERSE_REFRESH_SLOW_SECONDS = 10        #   or slow answers (one timed-out call can take over 2 minutes:
                                          #   4 tries x 30 s timeout, plus the backoff)
UNIVERSE_REFRESH_BUDGET_SECONDS = 120     #   or once about 2 min of refresh time is used (checked before each call).
                                          #   Names not refreshed stay dropped
UNIVERSE_THIN_REFRESH_MAX = 50            # at most this many daily calls per build to refresh last build's
                                          # thin-history drops, so a name that trades again can come back
UNIVERSE_MAX_AGE_DAYS = 6                 # the universe is rebuilt weekly: when older than this
NASDAQ_LISTED_URL = "https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt"
OTHER_LISTED_URL = "https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt"

# ----------------------------------------------------------------- Scanner A: premarket gappers
GAP_MIN_PCT = 3.0                         # premarket price vs the prior close; the same floor as D3 below
MIN_PRICE = 3.0                           # skip low-priced stocks: wide spreads, erratic prints
PRIOR_CLOSE_PREFILTER_SLACK = 1.0         # quote-level prefilter at gap >= 3 - 1 = 2% vs EITHER quote field, then
                                          # the exact 3% test on the prior session's daily close
PRIOR_CLOSE_MAX_MISMATCH_PCT = 0.5        # daily close vs regular.regularMarketLastPrice disagreeing by more than
                                          # this -> "prior-close mismatch" data fault; the daily bar is used
PM_MIN_VOLUME = 20_000                    # premarket shares: enough interest for the premarket high to mean something
NO_BARS_OUTAGE_SHARE = 0.50               # a gap candidate whose quote shows a trade today but which has no premarket
                                          # 5-min bar is an info note: odd-lot prints make no candle. FAILED (a likely
                                          # outage) only above 50% of the candidates that traded today
NO_BARS_CONTROL_SYMBOL = "SPY"            # the share test alone misfires on volatile days with many thin gappers, so an
                                          # outage also needs this liquid control to come back empty
NO_BARS_OUTAGE_MIN_NAMES = 3              # and at least 3 names missing bars, so one odd-lot name among 1-3
                                          # candidates stays an info note
MAX_GAPPERS = None                        # no cap: on a universe of thousands a cap would drop setups. The 9:00 / 9:25
                                          # messages show the top LIST_SHOW_TOP; scanner B checks them all
LIST_SHOW_TOP = 25
PM_WINDOW_START = "04:00"                 # premarket high = highest high of the 04:00-09:29 ET bars
PM_WINDOW_END = "09:30"                   # exclusive: bars that START before 09:30
SCANNER_A_START = "08:00"                 # every 5 min, 8:00-9:25 ET
SCANNER_A_END = "09:30"                   # exclusive
LIST_FIRST_AT = "09:00"                   # first Telegram list
LIST_FINAL_AT = "09:25"                   # final list, just before the open
REPLAY_PREFILTER_GAP_PCT = 2.0            # a replay has no historical quotes; a daily open gap >= 2% picks the names
                                          # whose premarket bars are then checked (D3 needs the open >= 3% anyway)

# ----------------------------------------------------------------- Scanner B: the six gap and go filters
# D1: price above the prior day's high (no number to set)
D2_SMA_DAYS = 200                         # D2: prior close above this simple moving average (long-term uptrend)
D3_MIN_GAP_PCT = 3.0                      # D3: the 9:30 open vs the prior close
# I1: price above the premarket high (no number to set)
# I2: price above the regular-hours high so far, excluding the current bar (no number to set)
I3_RVOL_MIN = 2.0                         # I3: relative volume, at least twice normal
I3_RVOL_LOOKBACK = 14                     # normal = mean cumulative volume to the same time of day, 14 prior sessions
BAR_MINUTES = 5
EARLIEST_ENTRY = "10:05"                  # skip the first half hour, when breakouts fail most and volume is noisy
LATEST_ENTRY = "15:30"                    # leave time for the trade to work before the close
FORCE_CLOSE = "15:51"                     # flat before the closing auction; no overnight risk
EARLY_CLOSE_LATEST_ENTRY_MIN_BEFORE = 30  # on a 13:00 early close keep the same offsets: last entry close-30m (12:30),
EARLY_CLOSE_FORCE_MIN_BEFORE = 9          #   flat at close-9m (12:51)
BAR_SETTLE_SECONDS = 20                   # wait after the 5-min mark so Schwab has the just-closed bar

# ----------------------------------------------------------------- exit set 1: "swing-trail" (the score of record)
STOP_LOD_PCT = 1.0                        # initial stop = low of day - 1%
PARTIAL_R = 0.75                          # sell the first part here (1R = entry - stop)
PARTIAL_FRACTION = 1.0 / 3.0
BREAKEVEN_R = 1.0                         # stop to entry here
SWING_BARS_EACH_SIDE = 2                  # then trail under swing lows: lower than the 2 bars before AND the 2 after
TRAIL_OFFSET = 0.01                       # new stop = swing low - $0.01
PARTIAL_STOP_MULT = 0.99                  # after the 0.75R partial the stop goes to entry * 0.99
EXIT_MODE = "swing_trail"                 # gap_and_go.simulate_exits mode ("baseline" = same stop, no partial/BE/trail)
SWING_TRAIL_SET = "swing-trail"           # alerts.csv rule_set value; a row with no rule_set belongs to this set

# ----------------------------------------------------------------- exit set 2: "EMA-trail" (scored beside set 1)
# Entries are unchanged (the same six filters fire the alert); only stop, targets, size and score differ.
#   stop   = min(premarket high, regular-hours low of day through the signal bar) * 0.99
#            (gap_and_go.initial_stop "lod_or_pmh"); 1R = price - stop in the alert, entry - stop in the score
#   size   = the same 1% risk / 10% cap rule (gap_and_go.size_shares) on this set's 1R
#   +1R / +2R = resting limits for 1/3 each; fill at the level, or at the open if a bar opens above it; no slippage
#   the stop never moves and stays live for every open third
#   21-EMA leg: the last 1/3 is sold at the NEXT bar's open after any 5-min regular-hours CLOSE below the
#            21-EMA of 5-min closes, from the entry bar on (it does not wait for +2R). That exit slips 0.05%
#   EMA warm-up (gap_and_go.ema_line): the EMA runs over prior sessions' regular-hours 5-min closes, each cut
#            at its own close, into the day; score_eod fetches EMA_TRAIL_EMA_WARMUP_CALENDAR_DAYS of bars for it
#   flat 15:51 = the 15:50 bar's open (early close: close - 9 min), slipped, as in set 1
#   same bar reaching the stop and an unfilled +1R/+2R = stop first, flagged ambiguous (backtest/RULES.md section 5)
EMA_TRAIL_SET = "EMA-trail"               # alerts.csv rule_set value and the EOD line label
EMA_TRAIL_EXIT_MODE = "ema_trail"         # gap_and_go.simulate_exits mode (backtest exit set P)
EMA_TRAIL_EMA_WARMUP_CALENDAR_DAYS = 30   # the same 30 calendar days scanner_b fetches for RVOL

# ----------------------------------------------------------------- scoring
SLIPPAGE_PCT_PER_SIDE = 0.05              # backtest/RULES.md section 4; resting limits do not slip
COMMISSION_PER_SHARE = 0.0                # Schwab charges no commission on online US stock trades
RANDOM_CONTROL_DRAWS = 500                # random-entry control draws per ticker-day (backtest/RULES.md section 6)
KILL_MIN_SCORED = 30                      # the live kill rules start after this many scored alerts
# Worst drawdown each exit set may reach live before the kill rule trips. These are EXAMPLE limits: run the
# backtest, then set each one to the max drawdown (in R) your own run reports for that exit set.
BACKTEST_WORST_DD_R = 12.5
EMA_TRAIL_WORST_DD_R = 11.0
BACKTEST_WORST_DD_BY_SET = {SWING_TRAIL_SET: BACKTEST_WORST_DD_R, EMA_TRAIL_SET: EMA_TRAIL_WORST_DD_R}

# ----------------------------------------------------------------- risk / size lines (information only)
REFERENCE_ACCOUNT_USD = 100_000           # EXAMPLE account size for the size calculation; set your own
PLAY_SIZES_USD = (5_000, 10_000)          # EXAMPLE position sizes: the alert shows shares and $ risk at each
RISK_PER_TRADE_PCT = 1.0
MAX_POSITION_PCT = 10.0
MAX_TRADES_PER_DAY = 5                    # alerts past this number are tagged, not suppressed

# ----------------------------------------------------------------- economic news tag
FF_CALENDAR_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"   # free, no key needed
FF_CACHE_HOURS = 4                        # the feed answers 429 when asked too often
NEWS_COUNTRY = "USD"
NEWS_IMPACT = "High"
NEWS_TAG_BEFORE_MIN = 30                  # tag from 30 min before ...
NEWS_TAG_AFTER_MIN = 15                   # ... to 15 min after; a tag, never a block

# ----------------------------------------------------------------- catalyst line (optional, needs EXA_API_KEY)
CATALYST_ENABLED = True                   # with a key set, each alert says why the stock is moving. False = off
CATALYST_WINDOW_DAYS = 3                  # only pages published in the last 3 calendar days count, so on a Monday
                                          # Friday's news still does
CATALYST_TIMEOUT_SECONDS = 8              # the longest an alert may wait for Exa; after that it goes out without the line
CATALYST_MAX_WORDS = 15                   # a longer reason is cut to this many words
CATALYST_RESULTS = 5                      # results to ask for in the fallback search

# ----------------------------------------------------------------- end of day / health
SCORE_EOD_AT = "16:30"
SCORE_EOD_UNTIL = "20:00"                 # a missed 16:30 run still scores up to 20:00
UNIVERSE_REFRESH_FROM = "07:00"           # weekly rebuild runs before the 8:00 scan on the first trading day it is stale
TOKEN_WARN_DAYS = 5                       # Schwab logins last 7 days: remind from day 5 ...
TOKEN_LAPSE_DAYS = 7                      # ... and pause at day 7
REAUTH_CMD = shell_command("schwab_client.py", "--login")
REAUTH_CONTEXT_MAX_AGE_HOURS = 168        # a reminder link stays usable until the next weekly one
BUYOUT_PIN_RATIO = 0.10                   # INFO tag only, never a filter: a stock pinned after a big gap,
                                          # (RTH high - RTH low so far) / (open - prior close) < 0.10, may be a buyout
SIGNAL_MAX_AGE_BARS = 2                   # a signal bar ending more than 2 bars before the decision is stale and fails
FAIL_REPEAT_MINUTES = 60                  # the same FAILED reason is re-sent at most once an hour

# ----------------------------------------------------------------- dry-run isolation
DRY = False                               # run.py sets True for --dry-run / --at: live files are never written


def out_path(name: str):
    """data/<name> live, data/dryrun/<name> under --dry-run / --at."""
    p = (DATA / "dryrun" / name) if DRY else (DATA / name)
    p.parent.mkdir(parents=True, exist_ok=True)
    return p
