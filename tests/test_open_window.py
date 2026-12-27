"""RULES.md A6: backtest/open_window.py signal, control and 52-week-high filter. Hand-built bars, no network."""
import datetime as dt
import sys
import unittest
from pathlib import Path

import pandas as pd

from helpers import DAY, bars, daily

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backtest"))
import open_window as OW  # noqa: E402


def rth(closes, start="09:30"):
    t = dt.datetime.combine(DAY, dt.time(*map(int, start.split(":"))))
    rows = []
    for c in closes:
        rows.append((t.strftime("%H:%M"), c - 0.1, c + 0.2, c - 0.3, c, 1000))
        t += dt.timedelta(minutes=5)
    return bars(DAY, rows)


class TestSignals(unittest.TestCase):
    def test_first_bar_breaks(self):
        r = rth([101, 102, 103])
        self.assertEqual(OW.p_signal(r, 100.5).strftime("%H:%M"), "09:30")

    def test_third_bar_breaks(self):
        r = rth([100, 100.2, 100.8, 101])
        self.assertEqual(OW.p_signal(r, 100.5).strftime("%H:%M"), "09:40")     # ends 09:45

    def test_after_window_no_signal(self):
        r = rth([100, 100.1, 100.2, 101, 102])                                 # 09:45 bar ends 09:50: too late
        self.assertIsNone(OW.p_signal(r, 100.5))

    def test_close_equal_pmh_is_not_a_break(self):
        self.assertIsNone(OW.p_signal(rth([100.5, 100.5, 100.5]), 100.5))

    def test_no_pmh(self):
        self.assertIsNone(OW.p_signal(rth([101]), None))

    def test_open_control(self):
        self.assertEqual(OW.o_signal(rth([100, 101])).strftime("%H:%M"), "09:30")
        self.assertIsNone(OW.o_signal(rth([100, 101], start="09:35")))

    def test_ev_stop(self):
        r = rth([101, 102])
        ev = OW.ev_for(r, r.index[0], 100.5)
        self.assertAlmostEqual(ev["stop"], (101 - 0.3) * 0.99)
        self.assertEqual(ev["signal_bar"], r.index[0].isoformat())


class TestFiftyTwoWeek(unittest.TestCase):
    def test_needs_252_sessions(self):
        self.assertIsNone(OW.above_52w(daily(200), DAY, 200.0))

    def test_above_and_below(self):
        d = daily(260)                                   # flat bars, close 100
        hi = float(d["high"].iloc[-252:].max())
        self.assertTrue(OW.above_52w(d, DAY, hi + 0.01))
        self.assertFalse(OW.above_52w(d, DAY, hi))

    def test_old_high_outside_window_ignored(self):
        d = daily(300)
        d.iloc[0, d.columns.get_loc("high")] = 500.0     # 300 sessions back: outside 252
        hi = float(d["high"].iloc[-252:].max())
        self.assertTrue(OW.above_52w(d, DAY, hi + 0.01))
        d.iloc[-100, d.columns.get_loc("high")] = 500.0  # inside 252
        self.assertFalse(OW.above_52w(d, DAY, hi + 0.01))


class TestCells(unittest.TestCase):
    def test_eight_cells(self):
        cl = OW.cells()
        self.assertEqual([c["id"] for c in cl], ["P01", "P02", "P03", "P04", "O01", "O02", "O03", "O04"])
        self.assertTrue(all(c["hold"] == "flat" and c["family"] == "W" for c in cl))
        self.assertEqual({(c["entry"], c["filter"], c["exit"]) for c in cl},
                         {(e, f, x) for e in "PO" for f in ("none", "52w") for x in ("VW", "E")})

    def test_build_only(self):
        self.assertLess(OW.bt.BUILD[1], OW.bt.SEALED_START)
        src = Path(OW.__file__).read_text()
        for banned in ("open_sealed(", "sealed_read(", "sealed_end("):
            self.assertNotIn(banned, src)


if __name__ == "__main__":
    unittest.main()
