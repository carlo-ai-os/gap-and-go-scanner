"""RULES.md A5: the near-VWAP pullback (gap_and_go.vwap_pullback near_pct) and backtest/near_vwap.py's
cells and trade split. Hand-built bars, no network."""
import random
import sys
import unittest
from pathlib import Path

import pandas as pd

from helpers import DAY, bars, ts
from test_filters import good_daily, prior_sessions, today_bars
import gap_and_go

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backtest"))
import near_vwap  # noqa: E402

UP = [("09:30", 100, 101, 99, 100, 1000), ("09:35", 100, 102, 100, 101.8, 1000)]


def old_rule(rth):
    """The A3 touch rule written out by hand (not imported)."""
    v_prev, v_sig = gap_and_go.vwap(rth.iloc[:-1]), gap_and_go.vwap(rth)
    pc = float(rth["close"].iloc[-2])
    lo, c = float(rth["low"].iloc[-1]), float(rth["close"].iloc[-1])
    return pc > v_prev and lo <= v_sig < c


def with_signal(low, close=102.0, high=102.5, vol=1):
    return bars(DAY, UP + [("09:40", 101.8, high, low, close, vol)])


class TestNearRule(unittest.TestCase):
    def test_p0_matches_old_rule_touch_pierce_miss(self):
        for low in (100.2, 100.633, 100.9, 101.6):         # pierce, about at VWAP, just above, well above
            r = with_signal(low, vol=1000)
            self.assertEqual(gap_and_go.vwap_pullback(r)[0], old_rule(r))
            self.assertEqual(gap_and_go.vwap_pullback(r, near_pct=0.0), gap_and_go.vwap_pullback(r))

    def test_p0_matches_old_rule_random_bars(self):
        rng = random.Random(7)
        for _ in range(500):
            rows, px = [], 100.0
            for i in range(rng.randint(2, 6)):
                o = px
                c = o * (1 + rng.uniform(-0.01, 0.01))
                lo = min(o, c) * (1 - rng.uniform(0, 0.008))
                hi = max(o, c) * (1 + rng.uniform(0, 0.008))
                rows.append((f"09:{30 + 5 * i:02d}", o, hi, lo, c, rng.randint(1, 5000)))
                px = c
            r = bars(DAY, rows)
            self.assertEqual(gap_and_go.vwap_pullback(r)[0], old_rule(r))
            self.assertEqual(gap_and_go.vwap_pullback(r, near_pct=0.0), gap_and_go.vwap_pullback(r))

    def test_low_03pct_above_vwap(self):
        r = with_signal(100.633 * 1.003)
        v = gap_and_go.vwap(r)
        gap = float(r["low"].iloc[-1]) / v - 1
        self.assertTrue(0.002 < gap < 0.005, gap)
        self.assertFalse(gap_and_go.vwap_pullback(r)[0])
        self.assertFalse(gap_and_go.vwap_pullback(r, near_pct=0.2)[0])
        ok, vw, why = gap_and_go.vwap_pullback(r, near_pct=0.5)
        self.assertTrue(ok)
        self.assertAlmostEqual(vw, v)
        self.assertIn("+0.5%", why)

    def test_band_edge(self):
        r = with_signal(100.633 * 1.005)
        v = gap_and_go.vwap(r)
        lo = float(r["low"].iloc[-1])
        self.assertEqual(gap_and_go.vwap_pullback(r, near_pct=0.5)[0], lo <= v * 1.005)

    def test_close_below_vwap_fails_any_p(self):
        r = with_signal(100.0, close=100.3, high=101.9)
        self.assertLess(float(r["close"].iloc[-1]), gap_and_go.vwap(r))
        for p in (0.0, 0.2, 0.5, 5.0):
            self.assertFalse(gap_and_go.vwap_pullback(r, near_pct=p)[0])

    def test_prev_close_below_vwap_fails_any_p(self):
        r = bars(DAY, [("09:30", 100, 101, 99, 100, 1000), ("09:35", 100, 100.2, 99, 99.2, 1000),
                       ("09:40", 99.2, 101, 99.9, 100.5, 1)])
        for p in (0.0, 0.2, 0.5, 5.0):
            self.assertFalse(gap_and_go.vwap_pullback(r, near_pct=p)[0])

    def test_evaluate_vwap_p0_identical(self):
        b = pd.concat([prior_sessions(), today_bars()])
        for at in ("10:05", "10:30", "11:00"):
            self.assertEqual(gap_and_go.evaluate_vwap(good_daily(), b, DAY, ts(DAY, at), near_pct=0.0),
                             gap_and_go.evaluate_vwap(good_daily(), b, DAY, ts(DAY, at)))

    def test_evaluate_vwap_passes_near_pct(self):
        b = pd.concat([prior_sessions(), today_bars()])
        ev = gap_and_go.evaluate_vwap(good_daily(), b, DAY, ts(DAY, "10:05"), near_pct=0.5)
        self.assertIn("VWAP +0.5%", ev["reasons"][-1])


class TestNearVwapScript(unittest.TestCase):
    def test_cells(self):
        cl = near_vwap.cells()
        self.assertEqual(len(cl), 36)
        self.assertEqual(len({c["id"] for c in cl}), 36)
        self.assertEqual(len({near_vwap.settings(c) for c in cl}), 36)
        w = [c for c in cl if c["id"].startswith("W")]
        self.assertEqual([c["id"] for c in w], [f"W{k:02d}" for k in range(1, 13)])
        self.assertTrue(all(c["near"] == 0.0 for c in w))
        n = [c for c in cl if c["id"].startswith("N")]
        self.assertEqual(sorted({c["near"] for c in n}), [0.2, 0.5])
        self.assertEqual(len(n), 24)

    def test_neighbors_no_collision(self):
        cl = near_vwap.cells()
        nb = near_vwap.make_neighbors(cl)
        by_id = {c["id"]: c for c in cl}
        for c in cl:
            ids = nb(c)
            self.assertEqual(len(ids), 2 + 1 + 2 + 1)      # near (3 opts), filter (2), exit (3), hold (2)
            for k in ids:
                diff = [p for p in ("near", "filter", "exit", "hold") if by_id[k][p] != c[p]]
                self.assertEqual(len(diff), 1)

    def test_split(self):
        t = lambda d, s, bar, r: {"date": d, "symbol": s, "signal_bar": bar, "r_net": r}  # noqa: E731
        touch = [t("2026-05-01", "A", "10:30", 1.0), t("2026-05-01", "B", "11:00", -1.0),
                 t("2026-05-02", "C", "10:10", 0.5)]
        near = [t("2026-05-01", "A", "10:30", 1.0),                 # same
                t("2026-05-01", "B", "10:15", 2.0),                 # earlier than the twin's 11:00
                t("2026-05-02", "C", "10:10", 0.5),                 # same
                t("2026-05-03", "D", "12:00", -0.5),                # new day
                t("2026-05-03", "E", "13:00", -1.5)]                # new day
        s = near_vwap.split(near, touch)
        self.assertEqual((s["same_n"], s["earlier_n"], s["new_day_n"], s["later_n"], s["touch_only_n"]),
                         (2, 1, 2, 0, 0))
        self.assertAlmostEqual(s["same_avg_r"], 0.75)
        self.assertAlmostEqual(s["earlier_avg_r"], 2.0)
        self.assertAlmostEqual(s["twin_on_earlier_avg_r"], -1.0)
        self.assertAlmostEqual(s["new_day_avg_r"], -1.0)

    def test_split_flags_impossible(self):
        t = lambda d, s, bar, r: {"date": d, "symbol": s, "signal_bar": bar, "r_net": r}  # noqa: E731
        s = near_vwap.split([t("2026-05-01", "A", "11:00", 1.0)],
                            [t("2026-05-01", "A", "10:30", 1.0), t("2026-05-02", "B", "10:30", 1.0)])
        self.assertEqual((s["later_n"], s["touch_only_n"]), (1, 1))

    def test_window_is_build_only(self):
        self.assertLess(near_vwap.bt.BUILD[1], near_vwap.bt.SEALED_START)
        src = Path(near_vwap.__file__).read_text()
        for banned in ("open_sealed", "sealed_read", "sealed_end", "SEALED_DRAWS"):
            self.assertNotIn(banned + "(", src)


if __name__ == "__main__":
    unittest.main()
