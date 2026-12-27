"""Data faults, universe shrink guard, macOS notification fallback, stable FAILED keys, end-of-day
guard, quiet-week coverage, entry-point wiring, atomic cache, one end-of-day message."""
import datetime as dt
import fcntl
import io
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import pandas as pd

import config as C
import econ_calendar
import health
import market_calendar as M
import notify
import run
import scanner_a
import scanner_b
import schwab_data as S
import score_eod
import universe
from helpers import DAY, bars, daily, ts
from test_filters import good_daily, prior_sessions, today_bars


class TempData(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.p = [mock.patch.object(C, "DATA", self.root), mock.patch.object(C, "CACHE", self.root / "cache"),
                  mock.patch.object(C, "DRY", False)]
        for x in self.p:
            x.start()
        notify.DRY_RUN = True

    def tearDown(self):
        for x in self.p:
            x.stop()
        self.tmp.cleanup()


def counting_send():
    sent = []
    return sent, (lambda text, title="": sent.append(text) or True)


# ----------------------------------------------------------------- data faults
class TestDataFaults(TempData):
    def test_scanner_a_gapper_without_premarket_bars_is_a_fault(self):
        rows = [{"symbol": s, "schwab_symbol": s, "market_cap": "2000000000"} for s in ("AAA", "BBB")]
        q = {s: {"last": 10.5, "prev_close": 10.0, "regular_last": 10.0, "quote_time": ts(DAY, "09:00").to_pydatetime(),
                 "trade_time": ts(DAY, "08:55").to_pydatetime()} for s in ("AAA", "BBB")}

        def intraday(sym, a, b):
            return bars(DAY, [("08:00", 10, 10.6, 10, 10.5, 30000)]) if sym == "AAA" else bars(DAY, [])
        state = {}
        with mock.patch.object(universe, "load", lambda: rows), mock.patch.object(S, "quotes", lambda s: q), \
                mock.patch.object(S, "daily_cached", lambda s, d: daily(5, close=10.0)), \
                mock.patch.object(S, "intraday", intraday):
            note = scanner_a.run_live(ts(DAY, "09:00").to_pydatetime(), state, lambda *_: None)
        # 1 of 2 candidates (50%, not > NO_BARS_OUTAGE_SHARE) = info note, no FAILED;
        # still recorded in the gappers file (the outage case is in tests/test_outage.py)
        self.assertIn("info: 1 no premarket bars", note)
        self.assertNotIn("failed", state)
        self.assertEqual(scanner_a.load(DAY)["no_bars"], ["BBB"])

    def test_data_fault_classes(self):
        d, now = good_daily(), ts(DAY, "10:20").to_pydatetime()
        self.assertEqual(scanner_b.data_fault({"reasons": ["x"]}, d.iloc[0:0], now), "no daily bars")
        self.assertEqual(scanner_b.data_fault({"reasons": ["no closed regular-hours bar"]}, d, now),
                         "no regular-hours bars (halt or feed)")
        self.assertIsNone(scanner_b.data_fault({"reasons": ["no closed regular-hours bar"]}, d,
                                               ts(DAY, "10:10").to_pydatetime()))    # late open is normal early
        self.assertEqual(scanner_b.data_fault({"reasons": ["signal bar stale (ended 10:00 ...)"]}, d, now),
                         "stale bars (halt or feed)")
        self.assertIsNone(scanner_b.data_fault({"reasons": ["D1 price 1 <= prior high 2"]}, d, now))

    def test_scanner_b_reports_data_faults_once_per_symbol_set(self):
        good = pd.concat([prior_sessions(), today_bars()])
        stale = pd.concat([prior_sessions(), today_bars().iloc[:-2]])          # feed stops after 09:55
        g = {"gappers": [{"schwab_symbol": "GOOD"}, {"schwab_symbol": "STALE"}]}
        sent, send = counting_send()
        state = {}
        with mock.patch.object(scanner_a, "load", lambda d: g), \
                mock.patch.object(S, "daily_cached", lambda s, d: good_daily()), \
                mock.patch.object(S, "intraday", lambda s, a, b: good if s == "GOOD" else stale), \
                mock.patch.object(econ_calendar, "all_events", lambda: ([], "x")), \
                mock.patch.object(econ_calendar, "covered_weeks", lambda: set()), \
                mock.patch.object(notify, "send", send):
            scanner_b.run_live(ts(DAY, "10:05").to_pydatetime(), state, lambda *_: None)   # GOOD alerts
            n_after_first = len(sent)
            scanner_b.run_live(ts(DAY, "10:30").to_pydatetime(), state, lambda *_: None)   # STALE faults
            scanner_b.run_live(ts(DAY, "10:35").to_pydatetime(), state, lambda *_: None)   # same set: deduped
        self.assertEqual(state["alerted"], ["GOOD"])
        self.assertIn("scanner_b|data|STALE", state["failed"])
        fails = [t for t in sent[n_after_first:] if "scanner_b data" in t]
        self.assertEqual(len(fails), 1)
        self.assertIn("STALE (stale bars (halt or feed))", fails[0])


# ----------------------------------------------------------------- universe shrink guard
class TestUniverseGuard(TempData):
    NL = "Symbol|Security Name|Market Category|Test Issue|Financial Status|Round Lot Size|ETF|NextShares\n" + \
         "".join(f"S{i:03d}|Co {i} Common Stock|Q|N|N|100|N|N\n" for i in range(100)) + "File Creation Time: x|||||||\n"
    OL = "ACT Symbol|Security Name|Exchange|CQS Symbol|ETF|Round Lot Size|Test Issue|NASDAQ Symbol\n"

    def build(self, caps, stats_short=None):
        class R:
            def __init__(self, t):
                self.text = t

            def raise_for_status(self):
                pass

        def get(url, timeout=30):
            return R(self.NL if "nasdaqlisted" in url else self.OL)

        def fake_caps(syms, stats=None):
            if stats is not None:
                stats.update(batches=1, short=stats_short or [])
            return caps
        with mock.patch("requests.get", get), mock.patch.object(S, "market_caps", fake_caps):
            return universe.build(log=lambda *_: None)   # thin-history step reads the (empty) temp cache only

    def test_normal_build_writes(self):
        caps = {f"S{i:03d}": (2e9, "EQUITY") for i in range(100)}
        self.assertEqual(len(self.build(caps)), 100)
        self.assertTrue((self.root / "universe.csv").exists())

    def test_missing_caps_keep_last_file(self):
        (self.root / "universe.csv").write_text("old\n")
        caps = {f"S{i:03d}": (2e9, "EQUITY") for i in range(97)}             # 3% missing
        with self.assertRaises(universe.UniverseShrink) as e:
            self.build(caps)
        self.assertIn("3/100 names had no market cap", str(e.exception))
        self.assertEqual((self.root / "universe.csv").read_text(), "old\n")

    def test_short_batch_keeps_last_file(self):
        (self.root / "universe.csv").write_text("old\n")
        caps = {f"S{i:03d}": (2e9, "EQUITY") for i in range(100)}
        with self.assertRaises(universe.UniverseShrink) as e:
            self.build(caps, stats_short=[("S000", 150, 200)])
        self.assertIn("batch(es) came back short", str(e.exception))
        self.assertEqual((self.root / "universe.csv").read_text(), "old\n")


# ----------------------------------------------------------------- macOS notification fallback
SAMPLE = "gap and go ALERT AAA · Stop $22.71 (LOD −1%) · 0.75R (sell ⅓) → BE · RVOL 2.4× · gap ≥3% ⚠ FOMC"


class TestMacFallback(unittest.TestCase):
    def test_text_travels_as_argument(self):
        cmd = notify.mac_command("gap and go AAA", SAMPLE)
        self.assertEqual(cmd[-2:], [SAMPLE, "gap and go AAA"])
        self.assertNotIn(SAMPLE, " ".join(cmd[:-2]))

    @unittest.skipUnless(shutil.which("osacompile"), "osacompile not available")
    def test_script_compiles(self):
        with tempfile.TemporaryDirectory() as d:
            args = ["osacompile", "-o", str(Path(d) / "n.scpt")]
            for line in notify.MAC_SCRIPT:
                args += ["-e", line]
            r = subprocess.run(args, capture_output=True)
            self.assertEqual(r.returncode, 0, r.stderr)

    @unittest.skipUnless(shutil.which("osascript"), "osascript not available")
    def test_non_ascii_round_trip_through_argv(self):
        # same argv path as mac_notify, but `return` instead of `display`: nothing shows on screen
        r = subprocess.run(["osascript", "-e", "on run argv", "-e", "return item 1 of argv", "-e", "end run",
                            SAMPLE], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), SAMPLE)

    def test_failure_is_logged(self):
        logged = []
        notify.set_logger(logged.append)
        try:
            with mock.patch("subprocess.run", lambda *a, **k: subprocess.CompletedProcess(a, 1, b"", b"")):
                self.assertFalse(notify.mac_notify("t", SAMPLE))
        finally:
            notify.set_logger(None)
        self.assertEqual(logged, ["mac notification failed: osascript rc 1"])


# ----------------------------------------------------------------- stable FAILED keys
class TestStableKeys(unittest.TestCase):
    def test_changing_counts_same_key_send_once(self):
        sent, send = counting_send()
        st, now = {}, ts(DAY, "08:30").to_pydatetime()
        with mock.patch.object(notify, "send", send):
            health.failed(st, "scanner_a quotes", "quotes 2380/2503 returned", now, key="scanner_a|coverage")
            health.failed(st, "scanner_a quotes", "quotes 2391/2503 returned", now + dt.timedelta(minutes=5),
                          key="scanner_a|coverage")
        self.assertEqual(len(sent), 1)


# ----------------------------------------------------------------- end-of-day guard
class TestScoreGuards(TempData):
    def alert(self, sym):
        return {"date": DAY.isoformat(), "symbol": sym, "alert_time": "10:05", "signal_bar": ts(DAY, "10:00").isoformat(),
                "price": 106.0, "stop": 103.0 * 0.99, "n_today": 1, "over_daily_cap": False, "news": []}

    def test_one_bad_fetch_does_not_block_scoring(self):
        def fetch(sym, a, b):
            if sym == "BAD":
                raise S.SchwabError("HTTP 500 x")
            return today_bars()
        rows = score_eod.score_day(DAY, [self.alert("BAD"), self.alert("GOOD")], fetch)
        self.assertEqual(rows[0]["status"], "data_error (SchwabError)")
        self.assertEqual(rows[1]["status"], "ok")

    def test_eod_line_not_sent_separately(self):
        sent, send = counting_send()
        state = {"alerts": [self.alert("GOOD")]}
        with mock.patch.object(S, "intraday", lambda s, a, b: today_bars()), mock.patch.object(notify, "send", send):
            score_eod.run_live(ts(DAY, "16:30").to_pydatetime(), state, lambda *_: None)
        self.assertEqual(sent, [])                       # DAY is a Wednesday: no weekly check either
        self.assertTrue(state["eod_line"].startswith(f"EOD {DAY}: 1 scored"))
        self.assertIn("scored", state)


# ----------------------------------------------------------------- quiet-week coverage
class TestQuietWeek(unittest.TestCase):
    def test_week_known_from_raw_feed(self):
        monday = (DAY - dt.timedelta(days=DAY.weekday())).isoformat()
        self.assertTrue(econ_calendar.covers(DAY, [], {monday}))
        self.assertEqual(scanner_b.news_tags(ts(DAY, "10:05").to_pydatetime(), [], {monday}), [])
        self.assertEqual(scanner_b.news_tags(ts(DAY, "10:05").to_pydatetime(), [], set()),
                         [scanner_b.NEWS_UNAVAILABLE])

    def test_weeks_of_raw_events_any_country(self):
        raw = [{"title": "x", "country": "JPY", "impact": "Low", "date": "2026-10-21T20:00:00-04:00"}]
        self.assertEqual(econ_calendar._weeks_of(raw), {"2026-10-19"})


# ----------------------------------------------------------------- entry-point wiring
class TestEntryPoint(TempData):
    def test_main_dry_run_task_scanner_a_writes_no_live_files(self):
        rows = [{"symbol": "AAA", "schwab_symbol": "AAA", "market_cap": "2000000000"}]
        q = {"AAA": {"last": 10.5, "prev_close": 10.0, "regular_last": 10.0, "quote_time": ts(DAY, "09:00").to_pydatetime(),
                     "trade_time": ts(DAY, "08:55").to_pydatetime()}}
        with mock.patch("sys.argv", ["run.py", "--dry-run", "--task", "scanner_a"]), \
                mock.patch.object(run, "SIDE_LOCK", self.root / "side.lock"), \
                mock.patch.object(run, "log_line", lambda s: None), \
                mock.patch.object(M, "now_et", lambda: ts(DAY, "09:00").to_pydatetime()), \
                mock.patch.object(health, "token_age_days", lambda p, now=None: 1.0), \
                mock.patch.object(universe, "load", lambda: rows), mock.patch.object(S, "quotes", lambda s: q), \
                mock.patch.object(S, "daily_cached", lambda s, d: daily(5, close=10.0)), \
                mock.patch.object(S, "intraday", lambda s, a, b: bars(DAY, [("08:00", 10, 10.6, 10, 10.5, 30000)])):
            with redirect_stdout(io.StringIO()):
                rc = run.main()
        self.assertEqual(rc, 0)
        self.assertFalse((self.root / f"gappers_{DAY}.json").exists())
        self.assertFalse((self.root / f"state_{DAY}.json").exists())
        self.assertTrue((self.root / "dryrun" / f"gappers_{DAY}.json").exists())
        self.assertTrue((self.root / "dryrun" / f"state_{DAY}.json").exists())

    def test_second_live_lock_skip_sends_failed(self):
        lockp = self.root / "run.lock"
        holder = open(lockp, "a+")
        fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
        sent, send = counting_send()
        try:
            with mock.patch("sys.argv", ["run.py"]), mock.patch.object(run, "LOCK", lockp), \
                    mock.patch.object(run, "LOCK_SKIPS", self.root / "skips"), \
                    mock.patch.object(run, "log_line", lambda s: None), mock.patch.object(notify, "send", send):
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(run.main(), 3)
                    self.assertEqual(sent, [])
                    self.assertEqual(run.main(), 3)
        finally:
            fcntl.flock(holder, fcntl.LOCK_UN)
            holder.close()
            notify.DRY_RUN = True
        self.assertEqual(len(sent), 1)
        self.assertIn("two runs in a row skipped", sent[0])


# ----------------------------------------------------------------- atomic cache
class TestAtomicCache(TempData):
    def test_daily_cache_written_via_replace(self):
        with mock.patch.object(S, "daily", lambda s, a, b: good_daily()):
            df = S.daily_cached("AAA", DAY)
        d = self.root / "cache" / "daily"
        self.assertEqual(sorted(p.name for p in d.iterdir()), ["AAA.csv", "AAA.fetched"])   # no .tmp left
        self.assertEqual(len(pd.read_csv(d / "AAA.csv", index_col=0)), len(df))


if __name__ == "__main__":
    unittest.main()
