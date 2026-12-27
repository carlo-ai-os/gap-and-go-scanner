"""One test per gap and go filter (pass and fail) plus the formula edge cases. Hand-built bars."""
import datetime as dt
import unittest

import pandas as pd

from helpers import DAY, bars, daily, flat_session, ts
import gap_and_go


def prior_sessions(n=14, vol=1000, afternoon_vol=None):
    """n prior weekday regular sessions, flat at 100; optional heavy volume from 12:00."""
    frames, d = [], DAY - dt.timedelta(days=1)
    while len(frames) < n:
        if d.weekday() < 5:
            f = flat_session(d, price=100.0, vol=vol)
            if afternoon_vol is not None:
                f.loc[f.index.time >= dt.time(12, 0), "volume"] = afternoon_vol
            frames.append(f)
        d -= dt.timedelta(days=1)
    return pd.concat(sorted(frames, key=lambda f: f.index[0]))


def today_bars(signal_close=106.0, pm_high=104.0, rth_vol=3000):
    rows = [("03:55", 103, 120, 103, 103, 999999)]          # before 04:00: excluded from the PM window
    rows += [("04:00", 102, 103, 102, 103, 5000), ("08:00", 103, pm_high, 103, 103.5, 5000),
             ("09:25", 103.5, 103.9, 103.4, 103.8, 5000)]
    rows += [("09:30", 104, 105, 103, 104.5, rth_vol), ("09:35", 104.5, 104.8, 103.5, 104, rth_vol),
             ("09:40", 104, 104.6, 103.2, 104.2, rth_vol), ("09:45", 104.2, 104.9, 104, 104.5, rth_vol),
             ("09:50", 104.5, 104.7, 104.1, 104.3, rth_vol), ("09:55", 104.3, 104.9, 104.2, 104.8, rth_vol),
             ("10:00", 104.8, 106.5, 104.7, signal_close, rth_vol),
             ("10:05", 106, 107, 105.8, 106.8, rth_vol)]
    return bars(DAY, rows)


def good_daily():
    # 199 closes at 90 then 100: SMA200 = 90.05 < prior close 100; prior high 101
    return daily(200, close=90.0, last_close=100.0, last_high=101.0)


class TestD1(unittest.TestCase):
    def test_pass(self):
        ok, hi, _ = gap_and_go.d1_above_prior_high(101.5, good_daily(), DAY)
        self.assertTrue(ok)
        self.assertEqual(hi, 101.0)

    def test_fail(self):
        self.assertFalse(gap_and_go.d1_above_prior_high(101.0, good_daily(), DAY)[0])   # equal is not above


class TestD2(unittest.TestCase):
    def test_pass(self):
        ok, sma, _ = gap_and_go.d2_prior_close_above_sma(good_daily(), DAY)
        self.assertTrue(ok)
        self.assertAlmostEqual(sma, 90.05)

    def test_fail(self):
        d = daily(200, close=100.0, last_close=95.0)          # SMA 99.975 > 95
        self.assertFalse(gap_and_go.d2_prior_close_above_sma(d, DAY)[0])

    def test_short_history_fails_closed(self):
        self.assertFalse(gap_and_go.d2_prior_close_above_sma(daily(150, close=90, last_close=100), DAY)[0])

    def test_uses_prior_sessions_only(self):
        d = daily(200, close=90.0, last_close=100.0, today_open=1.0)   # a row for DAY must be ignored
        ok, sma, _ = gap_and_go.d2_prior_close_above_sma(d, DAY)
        self.assertTrue(ok)
        self.assertAlmostEqual(sma, 90.05)


class TestD3(unittest.TestCase):
    def test_pass_uses_930_open(self):
        ok, g, _ = gap_and_go.d3_gap(today_bars(), good_daily(), DAY)       # 09:30 open 104 vs 100
        self.assertTrue(ok)
        self.assertAlmostEqual(g, 4.0)

    def test_fail(self):
        b = today_bars()
        b.loc[ts(DAY, "09:30"), "open"] = 102.9
        self.assertFalse(gap_and_go.d3_gap(b, good_daily(), DAY)[0])

    def test_falls_back_to_daily_open(self):
        d = daily(200, close=90.0, last_close=100.0, today_open=103.0)
        ok, g, _ = gap_and_go.d3_gap(bars(DAY, [("08:00", 1, 1, 1, 1, 1)]), d, DAY)
        self.assertTrue(ok)
        self.assertAlmostEqual(g, 3.0)


class TestI1(unittest.TestCase):
    def test_pm_high_window(self):
        # 03:55 bar (high 120) excluded, 09:25 bar included, regular-hours bars excluded
        self.assertEqual(gap_and_go.premarket_high(today_bars(pm_high=104.0), DAY), 104.0)
        b = bars(DAY, [("04:00", 1, 2, 1, 1, 10), ("09:25", 1, 3, 1, 1, 10), ("09:30", 1, 9, 1, 1, 10)])
        self.assertEqual(gap_and_go.premarket_high(b, DAY), 3.0)
        self.assertEqual(gap_and_go.premarket_volume(b, DAY), 20.0)

    def test_pm_window_upto(self):
        b = bars(DAY, [("08:00", 1, 2, 1, 1, 10), ("09:00", 1, 5, 1, 1, 10)])
        self.assertEqual(gap_and_go.premarket_high(b, DAY, upto=ts(DAY, "09:00").to_pydatetime()), 2.0)

    def test_pass(self):
        self.assertTrue(gap_and_go.i1_above_pm_high(104.01, 104.0)[0])

    def test_fail(self):
        self.assertFalse(gap_and_go.i1_above_pm_high(104.0, 104.0)[0])

    def test_no_pm_bars_fails_closed(self):
        self.assertFalse(gap_and_go.i1_above_pm_high(200.0, None)[0])


class TestI2(unittest.TestCase):
    def test_hod_excludes_current_bar(self):
        b = bars(DAY, [("09:30", 10, 11, 9, 10, 1), ("09:35", 10, 12, 9, 11.5, 1)])
        self.assertEqual(gap_and_go.hod_before(b), 11.0)               # not 12 (the current bar's own high)
        self.assertTrue(gap_and_go.i2_above_hod(11.5, b)[0])

    def test_fail(self):
        b = bars(DAY, [("09:30", 10, 11, 9, 10, 1), ("09:35", 10, 12, 9, 10.9, 1)])
        self.assertFalse(gap_and_go.i2_above_hod(10.9, b)[0])

    def test_rth_only(self):
        # a premarket high above everything must not count toward HOD (I1 covers it)
        full = bars(DAY, [("08:00", 10, 50, 9, 10, 1), ("09:30", 10, 11, 9, 10, 1), ("09:35", 10, 12, 9, 11.5, 1)])
        rth = gap_and_go.rth_bars(full, DAY)
        self.assertEqual(gap_and_go.hod_before(rth), 11.0)


class TestI3(unittest.TestCase):
    def test_time_of_day_baseline(self):
        hist = prior_sessions(afternoon_vol=1_000_000)          # afternoon volume must not enter a 10:05 baseline
        b = pd.concat([hist, today_bars(rth_vol=3000)])
        rv, n, today, base = gap_and_go.rvol(b, DAY, dt.time(10, 5))
        self.assertEqual(n, 14)
        self.assertEqual(base, 7 * 1000)                        # 09:30..10:00 = 7 bars
        self.assertEqual(today, 7 * 3000)
        self.assertAlmostEqual(rv, 3.0)

    def test_pass(self):
        b = pd.concat([prior_sessions(), today_bars(rth_vol=2000)])
        self.assertTrue(gap_and_go.i3_rvol(b, DAY, dt.time(10, 5))[0])   # exactly 2.0x passes (>=)

    def test_fail(self):
        b = pd.concat([prior_sessions(), today_bars(rth_vol=1999)])
        self.assertFalse(gap_and_go.i3_rvol(b, DAY, dt.time(10, 5))[0])

    def test_short_baseline_fails_closed(self):
        b = pd.concat([prior_sessions(n=10), today_bars(rth_vol=9000)])
        self.assertFalse(gap_and_go.i3_rvol(b, DAY, dt.time(10, 5))[0])

    def test_premarket_volume_not_counted(self):
        b = pd.concat([prior_sessions(), today_bars(rth_vol=3000)])
        self.assertEqual(gap_and_go.cum_volume_to(b, DAY, dt.time(10, 5)), 21000)


class TestEvaluate(unittest.TestCase):
    def setUp(self):
        self.b = pd.concat([prior_sessions(), today_bars()])
        self.d = good_daily()

    def test_all_six_pass_on_closed_bar(self):
        ev = gap_and_go.evaluate(self.d, self.b, DAY, ts(DAY, "10:05").to_pydatetime())
        self.assertTrue(ev["pass"], ev["reasons"])
        self.assertEqual(ev["signal_end"], "10:05")
        self.assertEqual(ev["price"], 106.0)                    # close of the 10:00 bar, not the open 10:05 bar
        self.assertAlmostEqual(ev["lod"], 103.0)
        self.assertAlmostEqual(ev["stop"], 103.0 * 0.99)

    def test_one_filter_failing_blocks(self):
        b = pd.concat([prior_sessions(), today_bars(signal_close=104.85)])   # below HOD-before 105
        ev = gap_and_go.evaluate(self.d, b, DAY, ts(DAY, "10:05").to_pydatetime())
        self.assertFalse(ev["pass"])
        self.assertFalse(ev["filters"]["I2"])
        self.assertTrue(ev["filters"]["I1"])

    def test_before_entry_window(self):
        ev = gap_and_go.evaluate(self.d, self.b, DAY, ts(DAY, "10:04").to_pydatetime())   # last closed bar ends 10:00
        self.assertFalse(ev["pass"])
        self.assertIn("outside entry window", ev["reasons"][0])

    def test_after_entry_window(self):
        late = pd.concat([prior_sessions(), flat_session(DAY, price=104, vol=3000)])
        ev = gap_and_go.evaluate(self.d, late, DAY, ts(DAY, "15:40").to_pydatetime())
        self.assertFalse(ev["pass"])
        self.assertIn("outside entry window", ev["reasons"][0])


class TestSize(unittest.TestCase):
    def test_risk_and_cap(self):
        # 1% of 100k = 1000 risk; R = 1 -> 1000 sh; 10% cap = 10000/50 = 200 sh -> 200
        self.assertEqual(gap_and_go.size_shares(50.0, 49.0, account=100_000), 200)
        # R = 10 -> 100 sh; cap 10000/50 = 200 -> 100
        self.assertEqual(gap_and_go.size_shares(50.0, 40.0, account=100_000), 100)
        self.assertEqual(gap_and_go.size_shares(50.0, 50.0, account=100_000), 0)


if __name__ == "__main__":
    unittest.main()
