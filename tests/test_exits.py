"""Each exit path of gap_and_go.simulate_exits on hand-built 5-min bars (entry 100, stop 98, R = 2:
0.75R level 101.5, 1R level 102)."""
import datetime as dt
import unittest

from helpers import DAY, bars, ts
import gap_and_go

FC = dt.time(15, 51)


def sim(rows, mode="swing_trail", entry_idx=0, stop=98.0, **kw):
    return gap_and_go.simulate_exits(bars(DAY, rows), entry_idx, stop, mode=mode, force_close=FC, **kw)


class TestExits(unittest.TestCase):
    def test_stop_hit_first_when_bar_touches_both(self):
        r = sim([("10:05", 100, 102.5, 97.9, 101, 1)])
        self.assertEqual([e["reason"] for e in r["exits"]], ["stop"])
        self.assertAlmostEqual(r["r_multiple"], -1.0)

    def test_partial_at_075R_moves_stop_to_entry_x099_next_bar(self):
        r = sim([("10:05", 100, 101.0, 99.5, 100.5, 1),
                 ("10:10", 100.5, 101.6, 99.2, 101.0, 1),       # 0.75R touched (not 1R); dips to 99.2, old stop 98 holds
                 ("10:15", 101.0, 101.2, 97.0, 97.5, 1)])       # stop now entry*0.99 = 99
        self.assertEqual([e["reason"] for e in r["exits"]], ["partial_0.75R", "be_or_trail_stop"])
        self.assertAlmostEqual(r["exits"][0]["price"], 101.5)
        self.assertAlmostEqual(r["exits"][0]["fraction"], 1 / 3, places=3)
        self.assertAlmostEqual(r["exits"][1]["price"], 99.0)
        self.assertAlmostEqual(r["r_multiple"], (1 / 3 * 1.5 + 2 / 3 * -1.0) / 2, places=3)

    def test_initial_stop_without_partial(self):
        r = sim([("10:05", 100, 101.0, 99.5, 100.5, 1), ("10:10", 100.5, 101.0, 97.5, 98.0, 1)])
        self.assertEqual([e["reason"] for e in r["exits"]], ["stop"])
        self.assertAlmostEqual(r["r_multiple"], -1.0)
        self.assertFalse(r["ambiguous"])

    def test_breakeven_at_1R_applies_next_bar(self):
        r = sim([("10:05", 100, 101.0, 99.5, 100.5, 1),
                 ("10:10", 100.5, 102.1, 99.5, 101.0, 1),       # 0.75R + 1R; dips below entry in the same bar: no exit
                 ("10:15", 101.0, 101.2, 99.9, 100.2, 1)])      # BE stop (100) hit
        self.assertEqual([e["reason"] for e in r["exits"]], ["partial_0.75R", "be_or_trail_stop"])
        self.assertAlmostEqual(r["exits"][1]["price"], 100.0)
        self.assertAlmostEqual(r["r_multiple"], (1 / 3 * 1.5) / 2, places=3)

    def test_swing_low_trail_two_bars_each_side(self):
        rows = [("09:30", 100.0, 100.5, 99.5, 100.0, 1),
                ("09:35", 101.3, 102.5, 101.2, 102.3, 1),       # partial + BE
                ("09:40", 102.3, 104.0, 102.0, 103.8, 1),
                ("09:45", 103.8, 104.5, 101.0, 101.5, 1),       # swing low 101.0 (lower than 2 before, 2 after)
                ("09:50", 102.6, 103.5, 102.5, 103.2, 1),
                ("09:55", 103.2, 104.0, 103.0, 103.5, 1),       # confirms the 09:45 swing -> stop 100.99
                ("10:00", 102.0, 102.2, 100.9, 101.0, 1)]       # trail stop hit
        r = sim(rows)
        self.assertEqual([e["reason"] for e in r["exits"]], ["partial_0.75R", "be_or_trail_stop"])
        self.assertAlmostEqual(r["exits"][1]["price"], 100.99)
        self.assertEqual(r["exits"][1]["time"], "10:00")
        self.assertAlmostEqual(r["r_multiple"], (1 / 3 * 1.5 + 2 / 3 * 0.99) / 2, places=3)

    def test_swing_needs_two_bars_after(self):
        rows = [("09:30", 100.0, 100.5, 99.5, 100.0, 1),
                ("09:35", 101.3, 102.5, 101.2, 102.3, 1),
                ("09:40", 102.3, 104.0, 102.0, 103.8, 1),
                ("09:45", 103.8, 104.5, 101.0, 101.5, 1),
                ("09:50", 102.6, 103.5, 102.5, 103.2, 1),       # only 1 bar after: not yet confirmed
                ("09:55", 103.0, 103.1, 100.5, 100.8, 1)]       # dips to 100.5: BE stop 100 still in force
        r = sim(rows)
        self.assertEqual(r["exits"][-1]["reason"], "end_of_data")
        self.assertAlmostEqual(r["final_stop"], 100.0)

    def test_trail_never_lowers_the_stop(self):
        rows = [("09:30", 100.0, 100.5, 99.5, 100.0, 1),
                ("09:35", 101.3, 102.5, 101.2, 102.3, 1),
                ("09:40", 102.3, 104.0, 102.0, 103.8, 1),
                ("09:45", 103.8, 104.5, 101.0, 101.5, 1),
                ("09:50", 102.6, 103.5, 102.5, 103.2, 1),
                ("09:55", 103.2, 104.0, 103.0, 103.5, 1),       # stop -> 100.99
                ("10:00", 103.5, 103.6, 101.5, 101.6, 1),
                ("10:05", 101.6, 101.8, 101.05, 101.1, 1),      # new swing low 101.05 ... lower one below
                ("10:10", 101.1, 101.9, 101.2, 101.8, 1),
                ("10:15", 101.8, 102.0, 101.3, 101.9, 1)]
        r = sim(rows)
        self.assertGreaterEqual(r["final_stop"], 100.99)

    def test_force_close_1551(self):
        rows = [("15:40", 100, 100.5, 99.8, 100.2, 1), ("15:45", 100.2, 100.6, 100.0, 100.4, 1),
                ("15:50", 100.6, 100.9, 100.3, 100.8, 1), ("15:55", 100.8, 101.0, 100.5, 100.9, 1)]
        r = sim(rows)
        self.assertEqual(r["exits"], [{"time": "15:50", "price": 100.6, "fill": 100.6, "fraction": 1.0,
                                       "reason": "force_close"}])

    def test_gap_through_stop_fills_at_open(self):
        r = sim([("10:05", 100, 100.5, 99.5, 100.0, 1), ("10:10", 97.0, 97.5, 96.0, 96.5, 1)])
        self.assertEqual(r["exits"][0]["reason"], "stop_gap")
        self.assertAlmostEqual(r["exits"][0]["price"], 97.0)

    def test_one_bar_through_075R_and_1R_takes_partial_and_breakeven(self):
        r = sim([("10:05", 100, 102.2, 99.5, 102.0, 1), ("10:10", 102.0, 102.1, 99.9, 100.0, 1)])
        self.assertEqual([e["reason"] for e in r["exits"]], ["partial_0.75R", "be_or_trail_stop"])
        self.assertAlmostEqual(r["exits"][1]["price"], 100.0)

    def test_ambiguous_bar_flagged(self):
        r = sim([("10:05", 100, 102.5, 97.9, 101, 1)])
        self.assertTrue(r["ambiguous"])

    def test_baseline_keeps_initial_stop_no_partial(self):
        r = sim([("10:05", 100, 103.0, 99.5, 102.5, 1), ("10:10", 102.5, 102.6, 97.5, 98.0, 1)], mode="baseline")
        self.assertEqual([e["reason"] for e in r["exits"]], ["stop"])
        self.assertAlmostEqual(r["exits"][0]["price"], 98.0)

    def test_baseline_flat_at_1551(self):
        rows = [("15:45", 100, 100.5, 99.8, 100.2, 1), ("15:50", 100.6, 100.9, 100.3, 100.8, 1)]
        r = sim(rows, mode="baseline")
        self.assertEqual(r["exits"][0]["reason"], "force_close")
        self.assertAlmostEqual(r["exits"][0]["price"], 100.6)

    def test_costs_slip_entry_and_stop_not_the_limit(self):
        r = sim([("10:05", 100, 101.0, 99.5, 100.5, 1),
                 ("10:10", 100.5, 101.6, 99.2, 101.0, 1),
                 ("10:15", 101.0, 101.2, 97.0, 97.5, 1)], slippage_pct=0.05)
        self.assertAlmostEqual(r["exits"][0]["fill"], 101.5)               # resting limit: no slippage
        self.assertAlmostEqual(r["exits"][1]["fill"], 99.0 * (1 - 0.0005))
        want = (1 / 3 * (101.5 - 100.05) + 2 / 3 * (99.0 * 0.9995 - 100.05)) / 2
        self.assertAlmostEqual(r["r_multiple"], want, places=4)
        self.assertAlmostEqual(r["gross_r"], (1 / 3 * 1.5 + 2 / 3 * -1.0) / 2, places=3)

    def test_gap_fill_slips(self):
        r = sim([("10:05", 100, 100.5, 99.5, 100.0, 1), ("10:10", 97.0, 97.5, 96.0, 96.5, 1)], slippage_pct=0.05)
        self.assertAlmostEqual(r["exits"][0]["fill"], 97.0 * 0.9995)

    def test_random_entry_control(self):
        import helpers
        day_bars = helpers.flat_session(DAY, price=100.0)
        day_bars["low"] = 99.0
        rs = gap_and_go.random_entry_control(day_bars, DAY, n=50, seed=1)
        self.assertEqual(len(rs), 50)
        self.assertTrue(all(abs(x) < 1e-9 for x in rs))                  # flat day: every draw exits at entry
        self.assertEqual(rs, gap_and_go.random_entry_control(day_bars, DAY, n=50, seed=1))   # seeded
        idx = gap_and_go.signal_indices_in_window(day_bars, DAY)
        self.assertEqual((day_bars.index[idx[0]] + gap_and_go.BAR).strftime("%H:%M"), "10:05")
        self.assertEqual((day_bars.index[idx[-1]] + gap_and_go.BAR).strftime("%H:%M"), "15:30")

    def test_entry_below_stop_is_no_trade(self):
        r = sim([("10:05", 97, 98, 96, 97, 1)])
        self.assertEqual(r["status"], "entry_at_or_below_stop")

    def test_entry_index_after_signal(self):
        b = bars(DAY, [("10:00", 1, 1, 1, 1, 1), ("10:05", 2, 2, 2, 2, 1)])
        self.assertEqual(gap_and_go.entry_index_after_signal(b, ts(DAY, "10:00").isoformat()), 1)
        self.assertIsNone(gap_and_go.entry_index_after_signal(b, ts(DAY, "10:05").isoformat()))


if __name__ == "__main__":
    unittest.main()
