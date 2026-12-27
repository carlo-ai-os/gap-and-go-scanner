"""Error paths and isolation: fake Schwab, temp data dir."""
import argparse
import datetime as dt
import fcntl
import http.client
import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import pandas as pd

import config as C
import econ_calendar
import market_calendar as M
import notify
import run
import scanner_a
import scanner_b
import schwab_data as S
import score_eod
import gap_and_go
from helpers import DAY, bars, daily, flat_session, ts
from test_filters import good_daily, prior_sessions, today_bars


class Resp:
    def __init__(self, code, body=None):
        self.status_code, self._b = code, body or {}

    def json(self):
        return self._b


class TempData(unittest.TestCase):
    """Points config.DATA at a temp dir; restores DRY afterwards."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.p = [mock.patch.object(C, "DATA", Path(self.tmp.name)), mock.patch.object(C, "DRY", False)]
        for x in self.p:
            x.start()
        notify.DRY_RUN = True

    def tearDown(self):
        for x in self.p:
            x.stop()
        self.tmp.cleanup()


# ----------------------------------------------------------------- retries
class TestRetries(unittest.TestCase):
    def setUp(self):
        self.p = [mock.patch.object(S, "_sleep", lambda s: None), mock.patch.object(S, "_throttle", lambda: None)]
        for x in self.p:
            x.start()

    def tearDown(self):
        for x in self.p:
            x.stop()

    def seq(self, *items):
        it = iter(items)

        def fn(*a, **k):
            x = next(it)
            if isinstance(x, Exception):
                raise x
            return x
        fn.calls = 0
        return fn

    def test_transport_and_5xx_and_429_retried(self):
        import httpx
        fn = self.seq(OSError("reset"), httpx.ConnectError("x"), http.client.RemoteDisconnected("x"),
                      Resp(200, {"ok": 1}))
        self.assertEqual(S._call(fn), {"ok": 1})
        fn = self.seq(Resp(503), Resp(429), Resp(200, {"ok": 2}))
        self.assertEqual(S._call(fn), {"ok": 2})

    def test_gives_up_after_four_tries(self):
        fn = self.seq(Resp(500), Resp(502), Resp(503), Resp(504), Resp(200))
        with self.assertRaises(S.SchwabError) as e:
            S._call(fn)
        self.assertIn("after 4 tries", str(e.exception))

    def test_client_error_not_retried(self):
        n = []

        def fn(*a, **k):
            n.append(1)
            return Resp(400)
        with self.assertRaises(S.SchwabError):
            S._call(fn)
        self.assertEqual(len(n), 1)


# ----------------------------------------------------------------- per-symbol guard, news feed
class TestScannerBErrors(TempData):
    def test_one_bad_ticker_does_not_stop_the_check(self):
        now = ts(DAY, "10:05").to_pydatetime()
        good_bars = pd.concat([prior_sessions(), today_bars()])

        def intraday(sym, a, b):
            if sym == "BAD":
                raise S.SchwabError("HTTP 400 from get_price_history")
            return good_bars

        state = {}
        with mock.patch.object(scanner_a, "load", lambda d: {"gappers": [{"schwab_symbol": "BAD"},
                                                                        {"schwab_symbol": "GOOD"}]}), \
                mock.patch.object(S, "daily_cached", lambda s, d: good_daily()), \
                mock.patch.object(S, "intraday", intraday), \
                mock.patch.object(econ_calendar, "all_events", lambda: ([], "calendar unavailable (X)")), \
                mock.patch.object(econ_calendar, "covered_weeks", lambda: set()):
            note = scanner_b.run_live(now, state, lambda *_: None)
        self.assertEqual(state["alerted"], ["GOOD"])
        self.assertIn("1 not checked", note)
        self.assertTrue("scanner_b|symbols|BAD" in state["failed"])
        self.assertEqual(state["alerts"][0]["news"], [scanner_b.NEWS_UNAVAILABLE])

    def test_news_tags_when_calendar_covers_the_week(self):
        ev = [{"title": "CPI m/m", "country": "USD", "impact": "High", "date": "2026-10-21T10:00:00-04:00"}]
        self.assertEqual(scanner_b.news_tags(ts(DAY, "10:05").to_pydatetime(), ev),
                         ["⚠ CPI m/m 5 min ago (10:00 ET)"])
        self.assertEqual(scanner_b.news_tags(ts(DAY, "11:00").to_pydatetime(), ev), [])
        self.assertEqual(scanner_b.news_tags(ts(DAY, "11:00").to_pydatetime(), []), [scanner_b.NEWS_UNAVAILABLE])


# ----------------------------------------------------------------- scanner A
class TestScannerAErrors(TempData):
    ROWS = [{"symbol": s, "schwab_symbol": s, "market_cap": "2000000000"} for s in ("AAA", "BAD", "CCC")]

    def run_a(self, quotes):
        now = ts(DAY, "09:00").to_pydatetime()

        def intraday(sym, a, b):
            if sym == "BAD":
                raise OSError("boom")
            return bars(DAY, [("08:00", 10, 10.6, 10, 10.4, 30000)])
        state = {}
        import universe
        with mock.patch.object(universe, "load", lambda: self.ROWS), \
                mock.patch.object(S, "quotes", lambda syms: quotes), \
                mock.patch.object(S, "daily_cached", lambda s, d: daily(5, close=10.0)), \
                mock.patch.object(S, "intraday", intraday):
            scanner_a.run_live(now, state, lambda *_: None)
        return state, scanner_a.load(DAY)

    def q(self, last, t="09:00"):
        return {"last": last, "prev_close": 10.0, "regular_last": 10.0, "quote_time": ts(DAY, t).to_pydatetime(),
                "trade_time": ts(DAY, t).to_pydatetime()}

    def test_bad_symbol_skipped_and_reported(self):
        state, g = self.run_a({"AAA": self.q(10.4), "BAD": self.q(10.5), "CCC": self.q(10.0)})
        self.assertEqual([x["symbol"] for x in g["gappers"]], ["AAA"])
        self.assertEqual(g["skipped_symbols"], ["BAD (OSError)"])
        self.assertTrue("scanner_a|symbols|BAD (OSError)" in state["failed"])
        self.assertIsNone(g["quote_problem"])

    def test_partial_quote_set_fails_loudly(self):
        state, g = self.run_a({"AAA": self.q(10.4)})                                   # 1 of 3 back
        self.assertIn("quotes 1/3 returned", g["quote_problem"])
        self.assertTrue("scanner_a|coverage" in state["failed"])

    def test_coverage_problem_not_today(self):
        old = {s: {"quote_time": ts(DAY - dt.timedelta(days=3), "16:00").to_pydatetime()} for s in "ABC"}
        self.assertIn("3/3 quotes not stamped today", scanner_a.coverage_problem(3, old, DAY))
        fresh = {s: {"quote_time": ts(DAY, "08:30").to_pydatetime()} for s in "ABC"}
        self.assertIsNone(scanner_a.coverage_problem(3, fresh, DAY))


# ----------------------------------------------------------------- dry-run isolation
class TestDryRunIsolation(TempData):
    def test_dry_run_never_writes_live_files(self):
        now = ts(DAY, "09:00").to_pydatetime()
        with mock.patch.object(C, "DRY", True):
            scanner_a.write(DAY, now, [], 10)
            score_eod.append_csv([{"date": "2026-10-21", "symbol": "X", "status": "ok"}])
            run.save_state(DAY, True, {"x": 1})
        live = Path(self.tmp.name)
        self.assertFalse((live / f"gappers_{DAY}.json").exists())
        self.assertFalse((live / "alerts.csv").exists())
        self.assertFalse((live / f"state_{DAY}.json").exists())
        self.assertTrue((live / "dryrun" / f"gappers_{DAY}.json").exists())
        self.assertTrue((live / "dryrun" / "alerts.csv").exists())
        self.assertTrue((live / "dryrun" / f"state_{DAY}.json").exists())

    def test_live_writes_live_files(self):
        scanner_a.write(DAY, ts(DAY, "09:00").to_pydatetime(), [], 10)
        self.assertTrue((Path(self.tmp.name) / f"gappers_{DAY}.json").exists())


# ----------------------------------------------------------------- D3 halt fallback, stale bar
class TestHaltAndStale(unittest.TestCase):
    def halted(self):
        rows = [("08:00", 103, 104, 103, 103.5, 5000),
                ("09:55", 108, 108.5, 107.5, 108, 9000),            # halted until 09:55: no 09:30 bar
                ("10:00", 108, 108.2, 107.8, 108.1, 9000)]
        return bars(DAY, rows)

    def test_d3_uses_first_rth_bar_without_daily_row(self):
        d = good_daily()                                            # no row for DAY at all
        ok, g, _ = gap_and_go.d3_gap(self.halted(), d, DAY, upto=ts(DAY, "10:05").to_pydatetime())
        self.assertTrue(ok)
        self.assertAlmostEqual(g, 8.0)                              # 108 vs prior close 100

    def test_d3_ignores_bars_not_yet_closed(self):
        d = daily(200, close=90.0, last_close=100.0, today_open=101.0)
        ok, g, _ = gap_and_go.d3_gap(self.halted(), d, DAY, upto=ts(DAY, "09:55").to_pydatetime())
        self.assertAlmostEqual(g, 1.0)                              # 09:55 bar not closed: daily open last resort
        self.assertFalse(ok)

    def test_stale_signal_bar_fails(self):
        b = pd.concat([prior_sessions(), today_bars()])
        ev = gap_and_go.evaluate(good_daily(), b, DAY, ts(DAY, "10:25").to_pydatetime())   # last bar ended 10:10
        self.assertFalse(ev["pass"])
        self.assertIn("signal bar stale", ev["reasons"][0])
        ev = gap_and_go.evaluate(good_daily(), b, DAY, ts(DAY, "10:20").to_pydatetime())   # 2 bars old: allowed
        self.assertNotIn("stale", " ".join(ev["reasons"]))


# ----------------------------------------------------------------- early-close baseline
class TestEarlyCloseBaseline(unittest.TestCase):
    def test_prior_early_close_counts_to_1300_only(self):
        d = dt.date(2026, 11, 27)                                   # 13:00 close
        b = flat_session(d, end="16:00", vol=100)                   # bars to 16:00 (after-hours prints)
        self.assertEqual(gap_and_go.cum_volume_to(b, d, dt.time(16, 0)), 100 * 42)   # 09:30-12:55 = 42 bars


# ----------------------------------------------------------------- pin tag
class TestSmallFixes(unittest.TestCase):
    def test_last_trading_day_of_week(self):
        self.assertTrue(M.is_last_trading_day_of_week(dt.date(2026, 4, 2)))     # Good Friday follows
        self.assertFalse(M.is_last_trading_day_of_week(dt.date(2026, 4, 1)))
        self.assertTrue(M.is_last_trading_day_of_week(dt.date(2026, 10, 30)))
        self.assertTrue(M.is_last_trading_day_of_week(dt.date(2026, 12, 24)))   # Christmas Friday

    def test_kill_check_uses_exit_order(self):
        rows = [{"status": "ok", "date": "2026-10-21", "exit_time": "11:00", "r_net": 10, "r_random_mean": -9},
                {"status": "ok", "date": "2026-10-21", "exit_time": "10:00", "r_net": -10, "r_random_mean": -9},
                {"status": "ok", "date": "2026-10-21", "exit_time": "12:00", "r_net": -10, "r_random_mean": -9}]
        rows += [{"status": "ok", "date": "2026-10-22", "exit_time": "10:00", "r_net": 0, "r_random_mean": -9}
                 for _ in range(27)]
        self.assertIn("drawdown 10.0R", score_eod.kill_check(rows, worst_bt_dd=50))   # unsorted would be 20R

    def test_long_message_sent_as_plain_text(self):
        p = notify.payload("1", "<b>x</b> " + "a &amp; b " * 600)
        self.assertNotIn("parse_mode", p)
        self.assertLessEqual(len(p["text"]), notify.LIMIT)
        self.assertIn("a & b", p["text"])
        self.assertEqual(notify.payload("1", "<b>short</b>")["parse_mode"], "HTML")

    def test_buyout_pin_tag_info_only(self):
        ev = {"day": "2026-10-26", "signal_bar": "x", "price": 30.2, "lod": 29.9, "stop": 29.601,
              "rth_high": 30.4, "open": 30.0, "prior_close": 20.0,
              "values": {"D1": 20.5, "D2": 18.0, "D3": 50.0, "I1": 25.0, "I2": 30.1, "I3": 70.0}}
        a = scanner_b.build_alert("OLD", ev, ts(DAY, "13:15").to_pydatetime(), 1, [])
        self.assertEqual(a["info"], [scanner_b.PIN_TAG])
        self.assertAlmostEqual(a["pin_ratio"], 0.5 / 10.0, places=3)
        self.assertIn("possible buyout", scanner_b.alert_text(a))
        ev2 = dict(ev, rth_high=32.0, lod=28.0)
        self.assertEqual(scanner_b.build_alert("X", ev2, ts(DAY, "13:15").to_pydatetime(), 1, [])["info"], [])


# ----------------------------------------------------------------- lock, calendar dedupe
class TestRunGuards(unittest.TestCase):
    def test_replay_locked_prints_and_exits_nonzero(self):
        with tempfile.TemporaryDirectory() as d:
            lockp = Path(d) / "side.lock"
            holder = open(lockp, "a+")
            fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                with mock.patch.object(run, "SIDE_LOCK", lockp), \
                        mock.patch.object(run, "log_line", lambda s: None), \
                        mock.patch("sys.argv", ["run.py", "--at", "2026-10-26 10:35"]), \
                        mock.patch.object(C, "DRY", False):
                    out = io.StringIO()
                    with redirect_stdout(out):
                        rc = run.main()
            finally:
                fcntl.flock(holder, fcntl.LOCK_UN)
                holder.close()
                notify.DRY_RUN = True
        self.assertEqual(rc, 3)
        self.assertIn("locked by another run", out.getvalue())

    def test_calendar_missing_sent_once_a_day(self):
        sent = []
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(run, "CAL_STAMP", Path(d) / "stamp"), \
                mock.patch.object(M, "now_et", lambda: dt.datetime(2028, 1, 3, 9, 0, tzinfo=M.ET)), \
                mock.patch.object(notify, "send", lambda *a, **k: sent.append(a)), \
                mock.patch.object(run, "log_line", lambda s: None):
            args = argparse.Namespace(dry_run=False, task=None)
            self.assertEqual(run.live(args), 2)
            self.assertEqual(run.live(args), 2)
        self.assertEqual(len(sent), 1)


if __name__ == "__main__":
    unittest.main()
