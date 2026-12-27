"""Grid additions to gap_and_go.py (backtest RULES.md A1/A2): evaluate parameters, variant_pass, the
ema_trail / wide_targets exit modes with the 21-EMA trail, the overnight hold, and the live defaults
staying byte-for-byte. Hand-built bars (entry 100, stop 98, R = 2 unless stated)."""
import datetime as dt
import itertools
import random
import unittest

import pandas as pd

from helpers import DAY, bars, daily, ts
from test_filters import good_daily, prior_sessions, today_bars
import gap_and_go

FC = dt.time(15, 51)


def sim(rows, mode, entry_idx=0, stop=98.0, **kw):
    return gap_and_go.simulate_exits(bars(DAY, rows), entry_idx, stop, mode=mode, force_close=FC, **kw)


def full_day(price=100.0, start="09:30", end="16:00"):
    out, t = [], dt.datetime.combine(DAY, dt.time(*map(int, start.split(":"))))
    stop = dt.datetime.combine(DAY, dt.time(*map(int, end.split(":"))))
    while t < stop:
        out.append([t.strftime("%H:%M"), price, price + 0.2, price - 0.2, price, 1])
        t += dt.timedelta(minutes=5)
    return out


class TestEvaluateParams(unittest.TestCase):
    def setUp(self):
        self.b = pd.concat([prior_sessions(), today_bars()])
        self.d = good_daily()
        self.at = ts(DAY, "10:05")

    def test_defaults_unchanged(self):
        ev = gap_and_go.evaluate(self.d, self.b, DAY, self.at)
        self.assertTrue(ev["pass"])
        self.assertEqual(sorted(ev["filters"]), ["D1", "D2", "D3", "I1", "I2", "I3"])

    def test_min_gap(self):
        self.assertFalse(gap_and_go.evaluate(self.d, self.b, DAY, self.at, min_gap=5.0)["pass"])   # gap is 4%

    def test_rvol_off_drops_i3_only(self):
        b = pd.concat([prior_sessions(vol=10_000), today_bars()])         # RVOL 0.3x fails I3
        self.assertFalse(gap_and_go.evaluate(self.d, b, DAY, self.at)["pass"])
        ev = gap_and_go.evaluate(self.d, b, DAY, self.at, rvol_min=None)
        self.assertTrue(ev["pass"])
        self.assertNotIn("I3", ev["filters"])
        self.assertIsNotNone(ev["values"]["I3"])

    def test_resistance(self):
        d = self.d.copy()
        d.iloc[-30, d.columns.get_loc("high")] = 110.0                   # a high 30 sessions back
        ev = gap_and_go.evaluate(d, self.b, DAY, self.at, resistance_sessions=60)
        self.assertFalse(ev["filters"]["RES"])
        self.assertAlmostEqual(ev["values"]["RES"], 110.0)
        self.assertTrue(gap_and_go.evaluate(self.d, self.b, DAY, self.at, resistance_sessions=60)["pass"])

    def test_sma50_and_regime(self):
        self.assertTrue(gap_and_go.evaluate(self.d, self.b, DAY, self.at, sma_days=50)["pass"])
        ev = gap_and_go.evaluate(self.d, self.b, DAY, self.at, sma_days=50, regime=(False, "REGIME SPY down"))
        self.assertFalse(ev["pass"])
        self.assertFalse(ev["filters"]["REGIME"])

    def test_variant_pass_matches_evaluate(self):
        rng = random.Random(3)
        for trial in range(30):
            tb = today_bars(signal_close=rng.uniform(103, 108), pm_high=rng.uniform(103, 106))
            b = pd.concat([prior_sessions(vol=rng.choice([500, 1000, 3000])), tb])
            d = good_daily()
            if trial % 3 == 0:
                d.iloc[-20, d.columns.get_loc("high")] = rng.uniform(104, 108)
            base = gap_and_go.evaluate(d, b, DAY, self.at, resistance_sessions=60)
            t50 = gap_and_go.d2_prior_close_above_sma(d, DAY, 50)[0]
            for g, trend, rv, res, reg in itertools.product((3.0, 5.0), ("200", "50"), (True, False),
                                                            (False, True), (True, False)):
                kw = dict(min_gap=g, rvol_min=2.0 if rv else None, resistance_sessions=60 if res else None)
                if trend == "50":
                    kw.update(sma_days=50, regime=(reg, "r"))
                want = gap_and_go.evaluate(d, b, DAY, self.at, **kw)["pass"]
                got = gap_and_go.variant_pass(base, min_gap=g, trend_ok=None if trend == "200" else (t50 and reg),
                                       rvol_on=rv, resistance_on=res)
                self.assertEqual(got, want, (trial, g, trend, rv, res, reg))


class TestRegime(unittest.TestCase):
    def test_both_indexes_must_be_up_at_10(self):
        d = daily(5, close=100.0)
        up = bars(DAY, [("09:50", 100, 101, 100, 100.5, 1), ("09:55", 100.5, 101, 100, 100.8, 1),
                        ("10:00", 100.8, 101, 90, 90, 1)])                  # the 10:00 bar is not closed by 10:00
        dn = bars(DAY, [("09:55", 100, 100, 99, 99.5, 1)])
        self.assertTrue(gap_and_go.regime_ok({"SPY": up, "QQQ": up}, {"SPY": d, "QQQ": d}, DAY)[0])
        self.assertFalse(gap_and_go.regime_ok({"SPY": up, "QQQ": dn}, {"SPY": d, "QQQ": d}, DAY)[0])
        self.assertFalse(gap_and_go.regime_ok({"SPY": up, "QQQ": bars(DAY, [])}, {"SPY": d, "QQQ": d}, DAY)[0])


class TestStops(unittest.TestCase):
    def test_initial_stop_rules(self):
        self.assertAlmostEqual(gap_and_go.initial_stop(100.0, 95.0, "lod"), 99.0)
        self.assertAlmostEqual(gap_and_go.initial_stop(100.0, 95.0, "lod_or_pmh"), 94.05)
        self.assertAlmostEqual(gap_and_go.initial_stop(100.0, 105.0, "lod_or_pmh"), 99.0)
        self.assertEqual(gap_and_go.STOP_RULE["swing_trail"], "lod")
        self.assertEqual(gap_and_go.STOP_RULE["ema_trail"], "lod_or_pmh")


class TestEmaTrailWideTargets(unittest.TestCase):
    def test_ema_trail_targets(self):
        rows = [("10:05", 100, 100.5, 99.5, 100.2, 1),
                ("10:10", 100.2, 102.1, 100.0, 102.0, 1),        # +1R = 102 -> first third
                ("10:15", 102.0, 104.2, 101.9, 104.0, 1),        # +2R = 104 -> second third
                ("10:20", 104.0, 104.1, 100.5, 100.6, 1),        # closes below the EMA
                ("10:25", 101.0, 101.5, 100.8, 101.2, 1)]        # last third out at this open
        ema = [100.0, 100.5, 101.0, 101.5, 101.5]
        r = sim(rows, "ema_trail", ema=ema)
        self.assertEqual([e["reason"] for e in r["exits"]], ["target_1", "target_2", "ema_trail"])
        self.assertEqual([e["price"] for e in r["exits"]], [102.0, 104.0, 101.0])
        self.assertAlmostEqual(r["r_multiple"], (2 + 4 + 1) / 3 / 2, places=3)

    def test_wide_targets_levels(self):
        rows = [("10:05", 100, 102.7, 99.5, 102.5, 1),          # +1.3R = 102.6
                ("10:10", 102.5, 106.1, 102.4, 106.0, 1)]        # +3.0R = 106
        r = sim(rows, "wide_targets", ema=[90.0, 90.0])
        self.assertEqual([e["reason"] for e in r["exits"]], ["target_1", "target_2", "end_of_data"])
        self.assertAlmostEqual(r["exits"][0]["price"], 102.6)
        self.assertAlmostEqual(r["exits"][1]["price"], 106.0)

    def test_stop_never_moves_and_takes_the_rest(self):
        rows = [("10:05", 100, 102.1, 99.5, 101.5, 1), ("10:10", 101.5, 101.6, 97.0, 97.5, 1)]
        r = sim(rows, "ema_trail", ema=[90.0, 90.0])
        self.assertEqual([e["reason"] for e in r["exits"]], ["target_1", "stop"])
        self.assertAlmostEqual(r["exits"][1]["price"], 98.0)
        self.assertAlmostEqual(r["exits"][1]["fraction"], 2 / 3, places=3)

    def test_stop_first_when_bar_reaches_both(self):
        r = sim([("10:05", 100, 102.5, 97.5, 101, 1)], "ema_trail", ema=[90.0])
        self.assertEqual([e["reason"] for e in r["exits"]], ["stop"])
        self.assertTrue(r["ambiguous"])

    def test_ema_line_carries_prior_sessions(self):
        b = pd.concat([prior_sessions(n=2), today_bars()])
        e = gap_and_go.ema_line(b, DAY)
        self.assertEqual(len(e), len(gap_and_go.rth_bars(b, DAY)))
        self.assertLess(e[0], 104.5)                             # seeded by the flat 100 sessions


class TestOvernight(unittest.TestCase):
    def rows(self, last_close):
        r = full_day(100.0)
        for x in r:
            if x[0] == "10:00":
                x[2] = 106.0                                     # day high 106
        for x in r:
            if x[0] == "15:45":
                x[4] = last_close
                x[2] = max(x[2], last_close)
        return [tuple(x) for x in r]

    def test_strong_close_held_to_next_open(self):
        r = sim(self.rows(105.0), "baseline", entry_idx=1, stop=98.0, overnight=True, next_open=107.0,
                slippage_pct=0.05)
        self.assertTrue(r["held_overnight"])
        self.assertEqual(r["exits"][-1]["reason"], "overnight_open")
        self.assertAlmostEqual(r["exits"][-1]["price"], 107.0)

    def test_weak_close_goes_flat(self):
        r = sim(self.rows(101.0), "baseline", entry_idx=1, stop=98.0, overnight=True, next_open=107.0)
        self.assertFalse(r["held_overnight"])                   # 101 is below the top quarter of 99.8..106
        self.assertEqual(r["exits"][-1]["reason"], "force_close")

    def test_loser_never_held(self):
        r = sim(self.rows(105.0), "baseline", entry_idx=1, stop=98.0, overnight=True, next_open=107.0,
                entry_price=105.5)
        self.assertFalse(r["held_overnight"])

    def test_no_next_session_goes_flat(self):
        r = sim(self.rows(105.0), "baseline", entry_idx=1, stop=98.0, overnight=True, next_open=None)
        self.assertEqual(r["exits"][-1]["reason"], "force_close")

    def test_stop_live_after_1550(self):
        rows = self.rows(105.0)
        rows = [x if x[0] != "15:55" else ("15:55", 104, 104, 97, 97.5, 1) for x in rows]
        r = sim(rows, "baseline", entry_idx=1, stop=98.0, overnight=True, next_open=107.0)
        self.assertEqual(r["exits"][-1]["reason"], "stop")
        self.assertEqual(r["exits"][-1]["time"], "15:55")


class TestVwapPullback(unittest.TestCase):
    """RULES.md A3: entry W, the vw exit and the signal-bar-low stop."""

    def rth(self, rows):
        return bars(DAY, rows)

    def test_vwap_line_matches_vwap(self):
        b = today_bars()
        r = gap_and_go.rth_bars(b, DAY)
        line = gap_and_go.vwap_line(r)
        for i in range(len(r)):
            self.assertAlmostEqual(line[i], gap_and_go.vwap(r.iloc[:i + 1]))

    def test_pullback_pass_and_fail(self):
        up = [("09:30", 100, 101, 99, 100, 1000), ("09:35", 100, 102, 100, 101.8, 1000)]
        ok = self.rth(up + [("09:40", 101.8, 102, 100.2, 101.5, 1000)])      # dips to VWAP ~100.8, closes above
        self.assertTrue(gap_and_go.vwap_pullback(ok)[0])
        no_touch = self.rth(up + [("09:40", 101.8, 102.5, 101.6, 102.2, 1000)])
        self.assertFalse(gap_and_go.vwap_pullback(no_touch)[0])
        close_below = self.rth(up + [("09:40", 101.8, 102, 100.0, 100.1, 1000)])
        self.assertFalse(gap_and_go.vwap_pullback(close_below)[0])
        prev_below = self.rth([("09:30", 100, 101, 99, 100, 1000), ("09:35", 100, 100.2, 99, 99.2, 1000),
                               ("09:40", 99.2, 101, 99.0, 100.5, 1000)])
        self.assertFalse(gap_and_go.vwap_pullback(prev_below)[0])

    def test_evaluate_vwap_stop_and_daily_filter(self):
        b = pd.concat([prior_sessions(), today_bars()])
        ev = gap_and_go.evaluate_vwap(good_daily(), b, DAY, ts(DAY, "10:05"))
        self.assertAlmostEqual(ev["stop"], ev["signal_low"] * 0.99)
        self.assertEqual(set(ev["filters"]), {"D1", "D2", "D3", "RES", "W"})
        for df in gap_and_go.W_DAILY_FILTERS:
            self.assertEqual(gap_and_go.evaluate_vwap(good_daily(), b, DAY, ts(DAY, "10:05"), daily_filter=df)["pass"],
                             gap_and_go.vwap_variant_pass(ev, df))
        with self.assertRaises(ValueError):
            gap_and_go.evaluate_vwap(good_daily(), b, DAY, ts(DAY, "10:05"), daily_filter="x")

    def test_vw_exit_next_open_after_close_below(self):
        rows = [("10:05", 100, 100.5, 99.5, 100.2, 1), ("10:10", 100.2, 100.4, 99.0, 99.1, 1),
                ("10:15", 99.3, 99.6, 98.5, 99.0, 1)]
        r = sim(rows, "vw", vwap_l=[99.8, 99.8, 99.8])
        self.assertEqual([e["reason"] for e in r["exits"]], ["vwap_close_below"])
        self.assertAlmostEqual(r["exits"][0]["price"], 99.3)
        self.assertEqual(r["exits"][0]["time"], "10:15")

    def test_vw_hard_stop(self):
        r = sim([("10:05", 100, 100.5, 97.5, 99.9, 1)], "vw", vwap_l=[99.0])
        self.assertEqual([e["reason"] for e in r["exits"]], ["stop"])
        self.assertAlmostEqual(r["r_multiple"], -1.0)

    def test_random_control_bar_low_stop(self):
        r = gap_and_go.rth_bars(today_bars(), DAY)
        lows = r["low"].to_numpy()
        for mode in ("vw", "swing_trail", "baseline"):
            got = gap_and_go.random_entry_control(r, DAY, n=5, seed=1, mode=mode, stop_rule="signal_bar_low")
            self.assertTrue(all(isinstance(x, float) for x in got))
        # the signal-bar-low rule ignores the low of day
        self.assertAlmostEqual(gap_and_go.initial_stop(90.0, None, "signal_bar_low", bar_low=float(lows[-1])),
                               float(lows[-1]) * 0.99)


class TestLiveDefaultsByteForByte(unittest.TestCase):
    """swing_trail and baseline with no new arguments give the same dict as before (plus held_overnight)."""

    def test_random_days(self):
        rng = random.Random(7)
        for _ in range(200):
            rows, p, t = [], 100.0, dt.datetime(2026, 10, 21, 9, 30)
            for _k in range(78):
                o = p * (1 + rng.gauss(0, 0.003))
                h, lo = o * (1 + abs(rng.gauss(0, 0.004))), o * (1 - abs(rng.gauss(0, 0.004)))
                c = rng.uniform(lo, h)
                rows.append((t.strftime("%H:%M"), o, h, lo, c, 1))
                p, t = c, t + dt.timedelta(minutes=5)
            b = bars(DAY, rows)
            ei = rng.randrange(7, 70)
            stop = float(b["low"].iloc[:ei].min()) * 0.99
            for mode in ("swing_trail", "baseline"):
                a = gap_and_go.simulate_exits(b, ei, stop, mode=mode, force_close=FC, slippage_pct=0.05)
                o = gap_and_go.simulate_exits(b, ei, stop, mode=mode, force_close=FC, slippage_pct=0.05,
                                       overnight=False, next_open=None, ema=None)
                self.assertEqual(a, o)
                self.assertFalse(a["held_overnight"])


if __name__ == "__main__":
    unittest.main()
