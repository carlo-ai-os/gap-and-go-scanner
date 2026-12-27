"""Holiday/weekend gate, schedule, news-tag window, scanner A screen, health, notify. No network."""
import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path

from helpers import DAY, bars
import config as C
import econ_calendar
import health
import market_calendar as M
import notify
import run
import scanner_a
import score_eod
import gap_and_go


def et(y, mo, d, h, mi):
    return dt.datetime(y, mo, d, h, mi, tzinfo=M.ET)


class TestCalendarGate(unittest.TestCase):
    def test_weekend_closed(self):
        self.assertFalse(M.is_trading_day(dt.date(2026, 10, 24)))   # Saturday
        self.assertFalse(M.is_trading_day(dt.date(2026, 10, 25)))   # Sunday

    def test_holidays_closed(self):
        for d in (dt.date(2026, 11, 26), dt.date(2026, 12, 25), dt.date(2027, 3, 26), dt.date(2027, 7, 5),
                  dt.date(2027, 6, 18), dt.date(2026, 7, 3)):
            self.assertFalse(M.is_trading_day(d), d)

    def test_normal_day_open(self):
        self.assertTrue(M.is_trading_day(dt.date(2026, 10, 26)))
        self.assertEqual(M.session_close(dt.date(2026, 10, 26)), dt.time(16, 0))

    def test_early_close(self):
        d = dt.date(2026, 11, 27)
        self.assertTrue(M.is_trading_day(d))
        self.assertEqual(M.session_close(d), dt.time(13, 0))
        self.assertEqual(gap_and_go.entry_window(d, dt.time(13, 0))[1], dt.time(12, 30))
        self.assertEqual(gap_and_go.force_close_time(d, dt.time(13, 0)), dt.time(12, 51))

    def test_missing_year_fails_closed(self):
        with self.assertRaises(M.CalendarMissing):
            M.is_trading_day(dt.date(2028, 1, 3))

    def test_previous_trading_day_skips_holiday_and_weekend(self):
        self.assertEqual(M.previous_trading_day(dt.date(2026, 11, 27)), dt.date(2026, 11, 25))
        self.assertEqual(M.previous_trading_day(dt.date(2026, 10, 26)), dt.date(2026, 10, 23))


class TestSchedule(unittest.TestCase):
    def test_due_tasks(self):
        d = (2026, 10, 26)
        self.assertEqual(run.due_tasks(et(*d, 7, 30), {}, 1.0), [])
        self.assertEqual(run.due_tasks(et(*d, 7, 30), {}, 9.0), ["universe"])
        self.assertEqual(run.due_tasks(et(*d, 8, 0), {}, 1.0), ["scanner_a"])
        self.assertEqual(run.due_tasks(et(*d, 9, 25), {}, 1.0), ["scanner_a"])
        self.assertEqual(run.due_tasks(et(*d, 9, 30), {}, 1.0), [])
        self.assertEqual(run.due_tasks(et(*d, 10, 0), {}, 1.0), [])
        self.assertEqual(run.due_tasks(et(*d, 10, 5), {}, 1.0), ["scanner_b"])
        self.assertEqual(run.due_tasks(et(*d, 15, 34), {}, 1.0), ["scanner_b"])    # last bar ends 15:30
        self.assertEqual(run.due_tasks(et(*d, 15, 35), {}, 1.0), [])
        self.assertEqual(run.due_tasks(et(*d, 16, 30), {}, 1.0), ["score_eod"])
        self.assertEqual(run.due_tasks(et(*d, 16, 35), {"scored": "x"}, 1.0), [])

    def test_early_close_schedule(self):
        self.assertEqual(run.due_tasks(et(2026, 11, 27, 12, 34), {}, 1.0), ["scanner_b"])
        self.assertEqual(run.due_tasks(et(2026, 11, 27, 12, 35), {}, 1.0), [])
        self.assertEqual(run.due_tasks(et(2026, 11, 27, 13, 30), {}, 1.0), ["score_eod"])


class TestNewsTag(unittest.TestCase):
    EV = [{"title": "FOMC Statement", "country": "USD", "date": "2026-10-28T14:00:00-04:00", "impact": "High"},
          {"title": "ECB Rate", "country": "EUR", "date": "2026-10-28T14:00:00-04:00", "impact": "High"},
          {"title": "Crude Inventories", "country": "USD", "date": "2026-10-28T14:00:00-04:00", "impact": "Medium"}]

    def t(self, h, m):
        return econ_calendar.tags(et(2026, 10, 28, h, m), self.EV)

    def test_window_edges(self):
        self.assertEqual(self.t(13, 29), [])
        self.assertEqual(self.t(13, 30), ["⚠ FOMC Statement in 30 min (14:00 ET)"])
        self.assertEqual(self.t(13, 35), ["⚠ FOMC Statement in 25 min (14:00 ET)"])
        self.assertEqual(self.t(14, 0), ["⚠ FOMC Statement now (14:00 ET)"])
        self.assertEqual(self.t(14, 15), ["⚠ FOMC Statement 15 min ago (14:00 ET)"])
        self.assertEqual(self.t(14, 16), [])

    def test_only_usd_high(self):
        self.assertEqual(len(self.t(14, 0)), 1)

    def test_covers(self):
        self.assertTrue(econ_calendar.covers(dt.date(2026, 10, 26), self.EV))
        self.assertFalse(econ_calendar.covers(dt.date(2026, 10, 19), self.EV))


class TestScannerA(unittest.TestCase):
    ROWS = [{"symbol": s, "schwab_symbol": s, "market_cap": "2000000000"} for s in ("AAA", "BBB", "CCC", "DDD")]
    Q = {"AAA": {"last": 10.4, "regular_last": 10.0}, "BBB": {"last": 10.2, "regular_last": 10.0},
         "CCC": {"last": 2.9, "regular_last": 2.5}, "DDD": {"last": 20.6, "regular_last": 20.0}}
    DAILY = {"AAA": 10.0, "BBB": 10.0, "CCC": 2.5, "DDD": 20.0}

    def test_screen_gap_and_price(self):
        cands, mism, nop = scanner_a.screen(self.ROWS, self.Q, self.DAILY)
        self.assertEqual({c["symbol"] for c in cands}, {"AAA", "DDD"})     # BBB gap 2%, CCC price < $3
        self.assertEqual((mism, nop), ([], []))

    def test_finish_pm_volume_floor(self):
        cands, _, _ = scanner_a.screen(self.ROWS, self.Q, self.DAILY)
        b = {"AAA": bars(DAY, [("04:00", 10, 10.5, 10, 10.4, 15000), ("08:00", 10.4, 10.6, 10.3, 10.4, 5000)]),
             "DDD": bars(DAY, [("08:00", 20, 20.7, 20, 20.6, 19999)])}
        upto = dt.datetime.combine(DAY, dt.time(9, 0), tzinfo=M.ET)
        g = scanner_a.finish(cands, b, DAY, upto)
        self.assertEqual([x["symbol"] for x in g], ["AAA"])
        self.assertEqual(g[0]["pm_volume"], 20000)
        self.assertEqual(g[0]["pm_high"], 10.6)

    def test_lists_sent_once(self):
        notify.DRY_RUN = True
        st = {}
        scanner_a.send_lists_if_due(et(2026, 10, 26, 9, 0), st, [], 10)
        self.assertIn("list_first", st)
        self.assertNotIn("list_final", st)
        scanner_a.send_lists_if_due(et(2026, 10, 26, 9, 25), st, [], 10)
        self.assertIn("list_final", st)


class TestHealth(unittest.TestCase):
    def test_token_age(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "token.json"
            now = dt.datetime(2026, 10, 27, tzinfo=dt.timezone.utc)
            p.write_text(json.dumps({"creation_timestamp": (now - dt.timedelta(days=5.5)).timestamp()}))
            age = health.token_age_days(p, now)
            self.assertAlmostEqual(age, 5.5)
            self.assertIn("lapses at 7", health.token_warning(age))
            self.assertFalse(health.token_lapsed(age))
            self.assertIsNone(health.token_warning(4.9))
            self.assertIn("EXPIRED", health.token_warning(7.0))
            self.assertTrue(health.token_lapsed(7.0))
            self.assertTrue(health.token_lapsed(health.token_age_days(Path(d) / "missing.json")))

    def test_failed_deduped(self):
        notify.DRY_RUN = True
        st, now = {}, et(2026, 10, 26, 10, 0)
        health.failed(st, "scanner_b", "boom", now)
        first = dict(st["failed"])
        health.failed(st, "scanner_b", "boom", now + dt.timedelta(minutes=5))
        self.assertEqual(st["failed"], first)
        health.failed(st, "scanner_b", "boom", now + dt.timedelta(minutes=61))
        self.assertNotEqual(st["failed"], first)


class TestKillRules(unittest.TestCase):
    def rows(self, n, r, rnd):
        return [{"status": "ok", "r_net": r, "r_random_mean": rnd} for _ in range(n)]

    def test_needs_30(self):
        self.assertIsNone(score_eod.kill_check(self.rows(29, -1, 0)))

    def test_below_random_trips(self):
        self.assertTrue(score_eod.kill_check(self.rows(30, 0.1, 0.2)).startswith("KILL RULE TRIPPED"))

    def test_drawdown_trips(self):
        rows = self.rows(30, 0.5, 0.0) + self.rows(12, -1.0, -2.0)
        self.assertIn("drawdown 12.0R > worst backtest 10.0R", score_eod.kill_check(rows, worst_bt_dd=10.0))

    def test_ok(self):
        self.assertTrue(score_eod.kill_check(self.rows(30, 0.5, 0.0), worst_bt_dd=10.0).startswith("kill rules OK"))


class TestNotify(unittest.TestCase):
    def test_escape_underscores_and_tags(self):
        self.assertEqual(notify.esc("AAA_B <x> & y"), "AAA_B &lt;x&gt; &amp; y")


class TestScoreSummary(unittest.TestCase):
    def test_line(self):
        rows = [{"status": "ok", "symbol": "AAA", "r_net": 0.5, "r_baseline_net": 1.0, "r_random_mean": 0.1,
                 "over_daily_cap": False},
                {"status": "ok", "symbol": "BBB", "r_net": -1.0, "r_baseline_net": -0.5, "r_random_mean": -0.3,
                 "over_daily_cap": False}]
        s = score_eod.summary_line(DAY, rows)
        self.assertIn("swing-trail -0.50R net", s)
        self.assertIn("baseline +0.50R", s)
        self.assertIn("random entries avg -0.10R", s)
        self.assertEqual(score_eod.summary_line(DAY, []), f"EOD {DAY}: no gap and go alerts today.")


if __name__ == "__main__":
    unittest.main()
