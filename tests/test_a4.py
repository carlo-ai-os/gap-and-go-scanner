"""RULES.md A4 (backtest/a4.py): the primary draw never sees the signal bar; candidate days come
from day-level filters only; the secondary draw only enters at or after the signal bar."""
import datetime as dt
import inspect
import sys
import unittest
from pathlib import Path
from unittest import mock

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backtest"))
from helpers import DAY                                    # noqa: E402
from test_filters import good_daily, prior_sessions, today_bars   # noqa: E402
import a4                                                  # noqa: E402
import bt                                                  # noqa: E402
import run_grid as G                                       # noqa: E402
import gap_and_go                                                 # noqa: E402


def cand():
    b = pd.concat([prior_sessions(), today_bars()])
    return bt.Cand("TEST", DAY, dt.time(16, 0), good_daily(), b, 100.0, 103.8, 3.8, 20000, 104.0, None)


class TestA4(unittest.TestCase):
    def test_primary_has_no_signal_input(self):
        params = set(inspect.signature(a4.primary_draws).parameters)
        self.assertEqual(params, {"sim", "c", "cmb", "n"})
        self.assertNotIn("signal", inspect.getsource(a4.primary_draws).split('"""')[-1])

    def test_primary_is_random_entry_control_over_the_whole_window(self):
        c, sim = cand(), G.Sim()
        seen = []
        real = gap_and_go.simulate_exits

        def spy(day_bars, entry_idx, *a, **k):
            seen.append(entry_idx)
            return real(day_bars, entry_idx, *a, **k)
        with mock.patch.object(gap_and_go, "simulate_exits", spy):
            a4.primary_draws(sim, c, (False, "R", "flat"), n=50)
        rth = bt.day_rth(c)
        allowed = {i + 1 for i in gap_and_go.signal_indices_in_window(rth, DAY)}
        self.assertTrue(seen and set(seen) <= allowed)

    def test_candidate_day_uses_day_filters_only(self):
        flags = {"t200": True, "t50": False, "open_gap": 4.0, "pm_gap": 3.8}
        cells = {c["id"]: c for c in G.cells()}
        self.assertTrue(a4.candidate_day(flags, cells["G001"]))          # 3%, SMA200
        self.assertFalse(a4.candidate_day(flags, cells["G005"]))         # 3%, SMA50 + regime
        self.assertFalse(a4.candidate_day(dict(flags, open_gap=4.0, pm_gap=4.5), cells["G009"]))  # 5% cell
        self.assertTrue(a4.candidate_day(flags, cells["W01"]))
        self.assertFalse(a4.candidate_day(dict(flags, t200=False), cells["W01"]))

    def test_secondary_enters_at_or_after_signal(self):
        c, sim = cand(), G.Sim()
        rth = bt.day_rth(c)
        idxs = gap_and_go.signal_indices_in_window(rth, DAY)
        sig = idxs[len(idxs) // 2] if len(idxs) > 1 else idxs[0]
        seen = []
        real = gap_and_go.simulate_exits

        def spy(day_bars, entry_idx, *a, **k):
            seen.append(entry_idx)
            return real(day_bars, entry_idx, *a, **k)
        with mock.patch.object(gap_and_go, "simulate_exits", spy):
            before, after = a4.split_draws(sim, c, (False, "E", "flat"), sig, n=20)
        self.assertTrue(all(e - 1 >= sig for e in seen[len(seen) - len(after):]))
        self.assertTrue(all(e - 1 < sig for e in seen[:len(seen) - len(after)]))


if __name__ == "__main__":
    unittest.main()
