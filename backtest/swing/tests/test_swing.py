"""Swing backtest tests on hand-built bars (RULES_SWING.md §3-§6, §9).

Expected values are worked out by hand from the rules, not from the code.
NEGATIVE CASES: gap 7.9%; open == prior high; open below the 200-SMA; open == $3; 199 prior bars;
day-0 close/high/low or later bars changing the signal; a stop hit on day 0; a bar after the
window end reaching scoring; a second sealed open; a signal day inside the control pool; a control
draw from another year; sealed bars loaded before the open is logged; A1.1 screen fails ($4.9M
dollar volume, a zero-range day 0 or prior bar, one flat bar in 20, a prior bar 5 days back, an
11-day hole in the lookback, a dropped bar within 20, a name with a bar <= 0); weekend bars; a hold
counted in bars instead of NYSE sessions.

Run from the project folder:  python3 -m pytest backtest/swing/tests -q
"""
import datetime as dt
import math
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import swing_bt as SB  # noqa: E402


def base(n=201, px=10.0):
    """n flat bars at px (high px+0.1, low px-0.1)."""
    o = np.full(n, px)
    h = np.full(n, px + 0.1)
    l = np.full(n, px - 0.1)
    c = np.full(n, px)
    return o, h, l, c


def with_gap(open0=10.9, n=201, px=10.0):
    o, h, l, c = base(n, px)
    o = np.append(o, open0)
    h = np.append(h, open0 + 0.5)
    l = np.append(l, open0 - 0.2)
    c = np.append(c, open0 + 0.2)
    return o, h, l, c


class TestIndicators(unittest.TestCase):
    def test_sma_prior_excludes_today(self):
        c = np.arange(1.0, 11.0)                      # 1..10
        s = SB.sma_prior(c, 3)
        self.assertTrue(np.isnan(s[2]))
        self.assertAlmostEqual(s[3], 2.0)            # mean(1,2,3), not including c[3]=4
        self.assertAlmostEqual(s[9], 8.0)            # mean(7,8,9)

    def test_ema_seed_and_step(self):
        c = np.array([1, 2, 3, 4, 5, 6, 7, 8, 9], float)
        e = SB.ema(c, 8)
        self.assertTrue(np.isnan(e[6]))
        self.assertAlmostEqual(e[7], 4.5)            # mean of first 8
        self.assertAlmostEqual(e[8], 2 / 9 * 9 + 7 / 9 * 4.5)   # 5.5

    def test_ema_no_lookahead(self):
        c = np.linspace(10, 20, 50)
        e1 = SB.ema(c)
        c2 = c.copy()
        c2[30:] = 999
        e2 = SB.ema(c2)
        np.testing.assert_allclose(e1[:30], e2[:30])

    def test_adr20(self):
        h = np.full(30, 11.0)
        l = np.full(30, 10.0)
        a = SB.adr20(h, l)
        self.assertTrue(np.isnan(a[19]))
        self.assertAlmostEqual(a[20], 10.0)


class TestSignal(unittest.TestCase):
    def test_fires(self):
        o, h, l, c = with_gap(10.9)                  # 9% over the 10.0 close, > prior high 10.1
        self.assertTrue(SB.signals(o, h, l, c)[201])
        self.assertEqual(int(SB.signals(o, h, l, c).sum()), 1)

    def test_exactly_8pct_fires(self):
        o, h, l, c = with_gap(10.8)
        self.assertTrue(SB.signals(o, h, l, c)[201])

    def test_gap_79_no(self):
        o, h, l, c = with_gap(10.79)
        self.assertFalse(SB.signals(o, h, l, c)[201])

    def test_open_equal_prior_high_no(self):
        o, h, l, c = with_gap(10.9)
        h[200] = 10.9                                # open must be strictly above
        self.assertFalse(SB.signals(o, h, l, c)[201])

    def test_below_sma_no(self):
        o, h, l, c = with_gap(10.9)
        c[1:150] = 20.0                              # SMA of the 200 prior closes is far above 10.9
        o[1:150] = 20.0
        h[1:150] = 20.1
        l[1:150] = 19.9
        self.assertFalse(SB.signals(o, h, l, c)[201])

    def test_price_3_no(self):
        o, h, l, c = with_gap(3.0 * 1.0, px=2.7)     # 3.0/2.7 = 11% gap, but open not > $3
        self.assertFalse(SB.signals(o, h, l, c)[201])
        o, h, l, c = with_gap(3.01, px=2.7)
        self.assertTrue(SB.signals(o, h, l, c)[201])

    def test_199_prior_bars_no(self):
        o, h, l, c = with_gap(10.9, n=199)
        self.assertFalse(SB.signals(o, h, l, c).any())
        o, h, l, c = with_gap(10.9, n=200)           # exactly 200 prior bars -> fires
        self.assertTrue(SB.signals(o, h, l, c)[200])

    def test_day0_and_future_bars_do_not_change_signal(self):
        o, h, l, c = with_gap(10.9)
        o = np.append(o, [5, 5])
        h = np.append(h, [5.1, 5.1])
        l = np.append(l, [4.9, 4.9])
        c = np.append(c, [5, 5])
        ref = SB.signals(o, h, l, c)[201]
        c2, h2, l2 = c.copy(), h.copy(), l.copy()
        c2[201] = 1000.0                             # day-0 close: not in the prior-200 SMA
        h2[201] = 1000.0
        l2[201] = 0.5
        self.assertEqual(SB.signals(o, h2, l2, c2)[201], ref)
        self.assertTrue(ref)


class TestExits(unittest.TestCase):
    """Entry at open 100, day-0 low 98 -> stop 97.02. Costs 0.10%/side unless set to 0."""

    def bars(self, n_after=70, close=101.0):
        o = [100.0] + [close] * n_after
        h = [102.0] + [close + 0.5] * n_after
        l = [98.0] + [close - 0.5] * n_after
        c = [101.0] + [close] * n_after
        return [np.array(x, float) for x in (o, h, l, c)]

    def run1(self, o, h, l, c, x, cost=SB.COST, e=None):
        if e is None:
            e = np.zeros(len(c))                     # EMA far below: never triggers
        r = SB.simulate(o, h, l, c, e, [0], x, cost)
        return {k: (v[0] if hasattr(v, "__len__") else v) for k, v in r.items()}

    def test_x3_time_exit_with_costs(self):
        o, h, l, c = self.bars()
        c[5] = 104.0
        r = self.run1(o, h, l, c, "X3")
        self.assertEqual(r["exit_idx"], 5)
        self.assertEqual(r["reason"], 1)
        ef, xf, stop = 100 * 1.001, 104 * 0.999, 0.99 * 98
        self.assertAlmostEqual(r["stop"], 97.02)
        self.assertAlmostEqual(r["r_net"], (xf - ef) / (ef - stop))
        self.assertAlmostEqual(r["r_gross"], (104 - 100) / (100 - 97.02))
        self.assertAlmostEqual(r["pct_net"], xf / ef - 1)

    def test_x2_day20(self):
        o, h, l, c = self.bars()
        r = self.run1(o, h, l, c, "X2", cost=0)
        self.assertEqual((r["exit_idx"], r["reason"]), (20, 1))

    def test_stop_intraday_fill_at_stop(self):
        o, h, l, c = self.bars()
        l[2] = 96.0
        r = self.run1(o, h, l, c, "X3")
        self.assertEqual((r["exit_idx"], r["reason"]), (2, 0))
        self.assertAlmostEqual(r["exit_fill"], 97.02 * 0.999)

    def test_stop_gap_fill_at_open(self):
        o, h, l, c = self.bars()
        o[2], l[2] = 95.0, 94.0
        r = self.run1(o, h, l, c, "X3")
        self.assertEqual((r["exit_idx"], r["reason"]), (2, 0))
        self.assertAlmostEqual(r["exit_raw"], 95.0)
        self.assertAlmostEqual(r["exit_fill"], 95.0 * 0.999)

    def test_no_stop_on_day0(self):
        o, h, l, c = self.bars()
        c[0] = 98.0                                  # closes at its low: stop 97.02 not touched on day 0
        r = self.run1(o, h, l, c, "X3", cost=0)
        self.assertEqual((r["exit_idx"], r["reason"]), (5, 1))

    def test_stop_before_time_exit_same_day(self):
        o, h, l, c = self.bars()
        l[5] = 90.0
        c[5] = 110.0
        r = self.run1(o, h, l, c, "X3", cost=0)
        self.assertEqual((r["exit_idx"], r["reason"]), (5, 0))
        self.assertAlmostEqual(r["exit_raw"], 97.02)

    def test_x1_close_below_ema_sells_next_open(self):
        o, h, l, c = self.bars()
        e = np.full(len(c), 100.0)                   # closes at 101 are above
        c[3] = 99.5                                  # day 3 close below the EMA
        o[4] = 99.0
        r = self.run1(o, h, l, c, "X1", cost=0, e=e)
        self.assertEqual((r["exit_idx"], r["reason"]), (4, 2))
        self.assertAlmostEqual(r["exit_raw"], 99.0)

    def test_x1_next_open_below_stop_is_stop(self):
        o, h, l, c = self.bars()
        e = np.full(len(c), 100.0)
        c[3] = 99.5
        o[4], l[4] = 96.0, 95.0
        r = self.run1(o, h, l, c, "X1", cost=0, e=e)
        self.assertEqual((r["exit_idx"], r["reason"]), (4, 0))
        self.assertAlmostEqual(r["exit_raw"], 96.0)

    def test_x1_day0_close_counts(self):
        o, h, l, c = self.bars()
        e = np.full(len(c), 100.0)
        c[0] = 99.0
        r = self.run1(o, h, l, c, "X1", cost=0, e=e)
        self.assertEqual((r["exit_idx"], r["reason"]), (1, 2))

    def test_x1_uses_same_day_ema(self):
        o, h, l, c = self.bars()
        e = np.full(len(c), 100.0)
        e[3] = 102.0                                 # day 3: close 101 < EMA 102 (that day's value)
        r = self.run1(o, h, l, c, "X1", cost=0, e=e)
        self.assertEqual((r["exit_idx"], r["reason"]), (4, 2))

    def test_x1_max_hold_60(self):
        o, h, l, c = self.bars()
        r = self.run1(o, h, l, c, "X1", cost=0)
        self.assertEqual((r["exit_idx"], r["reason"]), (60, 1))

    def test_data_end(self):
        o, h, l, c = self.bars(n_after=3)
        r = self.run1(o, h, l, c, "X3", cost=0)
        self.assertEqual((r["exit_idx"], r["reason"]), (3, 3))
        self.assertAlmostEqual(r["exit_raw"], c[3])

    def test_entry_on_last_bar(self):
        o, h, l, c = self.bars(n_after=0)
        r = self.run1(o, h, l, c, "X2", cost=0)
        self.assertEqual((r["exit_idx"], r["reason"]), (0, 3))
        self.assertAlmostEqual(r["exit_raw"], 101.0)

    def test_vector_matches_single(self):
        rng = np.random.default_rng(1)
        n = 400
        c = 100 * np.cumprod(1 + rng.normal(0, 0.02, n))
        o = c * (1 + rng.normal(0, 0.01, n))
        h = np.maximum(o, c) * (1 + abs(rng.normal(0, 0.01, n)))
        l = np.minimum(o, c) * (1 - abs(rng.normal(0, 0.01, n)))
        e = SB.ema(c)
        E = np.arange(10, n)
        for x in SB.EXITS:
            v = SB.simulate(o, h, l, c, e, E, x)
            for t in (0, 77, 250, len(E) - 1):
                s = SB.simulate(o, h, l, c, e, [E[t]], x)
                self.assertEqual(int(v["exit_idx"][t]), int(s["exit_idx"][0]))
                self.assertAlmostEqual(float(v["r_net"][t]), float(s["r_net"][0]))


class TestWindowAndSeal(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.old = (SB.DATA, SB.SEALED_LOG, SB.OUT)
        SB.DATA, SB.OUT = self.tmp, self.tmp
        SB.SEALED_LOG = self.tmp / "sealed_open.log"

    def tearDown(self):
        SB.DATA, SB.SEALED_LOG, SB.OUT = self.old

    def test_load_cuts_at_end(self):
        idx = pd.to_datetime(["2018-12-28", "2018-12-31", "2019-01-02"])
        pd.DataFrame({"open": [10, 10, 10], "high": [11, 11, 11], "low": [9, 9, 9], "close": [10, 10, 10],
                      "volume": [1, 1, 1]}, index=idx).to_csv(self.tmp / "AAA.csv")
        df, _, _, _ = SB.load("AAA", SB.BUILD_END)
        self.assertEqual(df.index[-1].date(), dt.date(2018, 12, 31))
        self.assertEqual(len(df), 2)

    def test_assert_no_sealed_refuses(self):
        class D:
            sym = "AAA"
            dates = np.array([dt.date(2018, 12, 31), dt.date(2019, 1, 2)])
        with self.assertRaises(SystemExit):
            SB.assert_no_sealed({"AAA": D()}, SB.BUILD_END)

    def test_bad_bars_dropped(self):
        idx = pd.to_datetime(["2018-01-02", "2018-01-03", "2018-01-04", "2018-01-05"])
        df = pd.DataFrame({"open": [10, 0, 10, 13], "high": [11, 11, 9, 11], "low": [9, 9, 10, 9],
                           "close": [10, 10, 10, 10], "volume": [1] * 4}, index=idx)
        out, n, npos, ddates = SB.clean(df)
        self.assertEqual(n, 3)                        # price 0; high < low; open > high
        self.assertEqual(npos, 1)
        self.assertEqual(len(ddates), 3)
        self.assertEqual(len(out), 1)

    def test_weekend_bars_dropped(self):
        idx = pd.to_datetime(["2007-01-05", "2007-01-06", "2007-01-07", "2007-01-08"])   # Fri Sat Sun Mon
        df = pd.DataFrame({"open": [10] * 4, "high": [11] * 4, "low": [9] * 4, "close": [10] * 4,
                           "volume": [1] * 4}, index=idx)
        out, n, _, ddates = SB.clean(df)
        self.assertEqual(n, 2)
        self.assertEqual([d.weekday() for d in out.index], [4, 0])

    def test_final_logs_open_before_loading(self):
        calls = []
        orig = SB.load_all

        def fake(end, syms):
            calls.append(SB.sealed_opened())
            raise RuntimeError("stop after first load")
        SB.load_all = fake
        orig_universe, SB.universe = SB.universe, lambda: ["AAA"]
        try:
            with self.assertRaises(RuntimeError):
                SB.run(final=True)
        finally:
            SB.load_all = orig
        try:
            self.assertEqual(calls, [True])
            with self.assertRaises(SystemExit):          # and a second --final refuses
                SB.run(final=True)
        finally:
            SB.universe = orig_universe

    def test_open_sealed_once(self):
        SB.open_sealed("test")
        self.assertTrue(SB.sealed_opened())
        with self.assertRaises(SystemExit):
            SB.open_sealed("again")


class TestStatsAndControl(unittest.TestCase):
    def frame(self):
        rng = np.random.default_rng(7)
        n = 700
        dates = pd.bdate_range("2016-01-01", periods=n)
        c = 50 * np.cumprod(1 + rng.normal(0.0005, 0.015, n))
        o = c * (1 + rng.normal(0, 0.005, n))
        for i in (300, 450, 600):                    # three planted gaps
            o[i] = max(c[i - 1] * 1.12, c[i - 1] * 1.12)
            c[i] = o[i] * 1.01
        h = np.maximum(o, c) * 1.01
        l = np.minimum(o, c) * 0.99
        df = pd.DataFrame({"open": o, "high": h, "low": l, "close": c, "volume": 1e6}, index=dates)
        return SB.Sym("AAA", df, 0)

    def test_control_pool_excludes_signals_and_other_years(self):
        d = self.frame()
        sig = np.where(d.sig)[0]
        self.assertTrue(len(sig) >= 1)
        self.assertFalse((d.elig & d.sig).any())
        data = {"AAA": d}
        sessions = sorted(d.dates.tolist())
        res, ctrl = SB.run_window(data, sessions[0], sessions[-1], SB.COST, True, sessions)
        self.assertEqual(len(res["X1"]), len(sig))
        self.assertEqual(len(ctrl["X3"]["means"]), SB.N_DRAWS)

    def test_control_pool_same_year_only(self):
        d = SB.Sym("AAA", liquid_frame(n=600, gap_at=520, start="2016-01-01"), 0)
        self.assertTrue(d.sig[520])
        y = d.dates[520].year
        captured = []
        orig = SB.simulate

        def spy(o, h, l, c, e, E, x, cost=SB.COST, kb=None):
            captured.append(np.asarray(E))
            return orig(o, h, l, c, e, E, x, cost, kb)
        SB.simulate = spy
        try:
            sessions = sorted(d.dates.tolist())
            SB.run_window({"AAA": d}, sessions[0], sessions[-1], SB.COST, True, sessions)
        finally:
            SB.simulate = orig
        pools = [E for E in captured if len(E) > 1]
        self.assertTrue(pools)
        for E in pools:
            self.assertTrue(all(d.dates[i].year == y for i in E))
            self.assertNotIn(520, E.tolist())
        self.assertTrue(any(dd.year != y for dd in d.dates))   # the frame does span other years

    def test_mtm_telescopes_to_pct(self):
        d = self.frame()
        data = {"AAA": d}
        sessions = sorted(d.dates.tolist())
        res, _ = SB.run_window(data, sessions[0], sessions[-1], SB.COST, False, sessions)
        for x in SB.EXITS:
            pnl = SB.mtm_daily(res[x], data, sessions)
            self.assertAlmostEqual(pnl.sum(), sum(t["pct_net"] for t in res[x]))

    def test_open_counts(self):
        sessions = [dt.date(2018, 1, k) for k in (2, 3, 4, 5)]
        trades = [{"entry_date": sessions[0], "exit_date": sessions[2]},
                  {"entry_date": sessions[1], "exit_date": sessions[1]}]
        self.assertEqual(SB.open_counts(trades, sessions).tolist(), [1, 2, 1, 0])

    def test_pass_rules(self):
        s = {"trades": 30, "avg_pct": 0.1, "ctrl_pctl_pct": 96.7, "max_dd_usd": SB.DD_CAP_USD,
             "avg_pct_wo_best": 0.01, "years_positive_pct": 4, "years_traded": 8,
             "avg_r": -5.0, "ctrl_pctl": 0.0, "avg_r_wo_best": -1.0, "years_positive": 0}
        self.assertTrue(SB.pass_rules(s)["all"])              # A1.4: R never decides
        self.assertFalse(SB.pass_rules_r(s)["all"])
        self.assertFalse(SB.pass_rules({**s, "ctrl_pctl_pct": 96.6})["all"])
        self.assertFalse(SB.pass_rules({**s, "avg_pct": -0.01})["all"])
        self.assertFalse(SB.pass_rules({**s, "avg_pct_wo_best": 0.0})["all"])
        self.assertFalse(SB.pass_rules({**s, "years_positive_pct": 3})["all"])
        self.assertFalse(SB.pass_rules({**s, "trades": 29})["all"])
        self.assertFalse(SB.pass_rules({**s, "max_dd_usd": SB.DD_CAP_USD + 1})["all"])


def liquid_frame(n=260, gap_at=250, px=10.0, vol=1_000_000, start="2015-01-01"):
    """Weekday bars with real ranges, $10M/day dollar volume, one 12% gap at `gap_at`."""
    dates = pd.bdate_range(start, periods=n)
    c = np.full(n, px)
    o = np.full(n, px)
    o[gap_at] = px * 1.12
    c[gap_at] = px * 1.13
    h = np.maximum(o, c) * 1.01
    l = np.minimum(o, c) * 0.99
    return pd.DataFrame({"open": o, "high": h, "low": l, "close": c, "volume": np.full(n, float(vol))}, index=dates)


class TestScreenA1(unittest.TestCase):
    def sym(self, df, dropped_dates=(), nonpos=0):
        return SB.Sym("AAA", df, 0, nonpos, dropped_dates)

    def test_clean_frame_passes(self):
        d = self.sym(liquid_frame())
        self.assertTrue(d.sig_raw[250])
        self.assertTrue(d.sig[250], {k: bool(v[250]) for k, v in d.parts.items()})

    def test_adv_below_5m(self):
        d = self.sym(liquid_frame(vol=490_000))          # $4.9M a day
        self.assertTrue(d.sig_raw[250])
        self.assertFalse(d.parts["adv"][250])
        self.assertFalse(d.sig[250])

    def test_zero_range_day0_or_prior(self):
        for k in (249, 250):
            df = liquid_frame()
            px = float(df.iloc[k]["open"])
            for col in ("open", "high", "low", "close"):
                df.iloc[k, df.columns.get_loc(col)] = px            # o = h = l = c: a quote, no trading
            d = self.sym(df)
            self.assertFalse(d.parts["range"][250], k)
            self.assertFalse(d.sig[250], k)

    def test_one_flat_bar_in_20(self):
        df = liquid_frame()
        df.iloc[240, df.columns.get_loc("high")] = 10.0
        df.iloc[240, df.columns.get_loc("low")] = 10.0
        self.assertFalse(self.sym(df).parts["flat20"][250])
        df2 = liquid_frame()
        df2.iloc[229, df2.columns.get_loc("high")] = 10.0     # 21 bars back: outside the 20
        df2.iloc[229, df2.columns.get_loc("low")] = 10.0
        self.assertTrue(self.sym(df2).parts["flat20"][250])

    def test_prior_bar_stale(self):
        df = liquid_frame()
        idx = list(df.index)
        idx[250:] = [x + pd.Timedelta(days=7) for x in idx[250:]]   # prior bar 8+ days before day 0
        df.index = pd.DatetimeIndex(idx)
        self.assertFalse(self.sym(df).parts["prior_fresh"][250])

    def test_hole_in_lookback(self):
        df = liquid_frame()
        idx = list(df.index)
        idx[100:] = [x + pd.Timedelta(days=11) for x in idx[100:]]  # an 11+ day hole 150 bars back
        df.index = pd.DatetimeIndex(idx)
        d = self.sym(df)
        self.assertTrue(d.parts["prior_fresh"][250])
        self.assertFalse(d.parts["holes200"][250])
        idx = list(liquid_frame().index)
        idx[30:] = [x + pd.Timedelta(days=11) for x in idx[30:]]    # the hole is >200 bars back
        df.index = pd.DatetimeIndex(idx)
        self.assertTrue(self.sym(df).parts["holes200"][250])

    def test_dropped_bar_within_20(self):
        df = liquid_frame()
        near = [df.index[245].date() + dt.timedelta(days=0)]
        self.assertFalse(self.sym(df, dropped_dates=near).parts["dropped20"][250])
        far = [df.index[200].date()]
        self.assertTrue(self.sym(df, dropped_dates=far).parts["dropped20"][250])

    def test_adjusted_suspect_name(self):
        d = self.sym(liquid_frame(), nonpos=3)
        self.assertFalse(d.sig[250])
        self.assertFalse(d.elig.any())

    def test_control_pool_screened_and_excludes_raw_signals(self):
        d = self.sym(liquid_frame(vol=490_000))
        self.assertFalse(d.elig.any())                    # every day fails ADV
        d = self.sym(liquid_frame())
        self.assertFalse(d.elig[250])                     # a raw signal day is never a control day


class TestSessionsA1(unittest.TestCase):
    def test_target_bars_counts_sessions_not_bars(self):
        sess = [dt.date(2018, 1, 1) + dt.timedelta(days=k) for k in range(40)]
        sess = [x for x in sess if x.weekday() < 5]
        dates = [x for x in sess if x not in sess[3:6]]      # symbol missing sessions 3, 4, 5
        s64 = np.array(sess, dtype="datetime64[D]")
        kb = SB.target_bars(dates, [0], 5, s64)
        # 5th session after day 0 is sess[5] (missing) -> next bar is sess[6] = dates[3]
        self.assertEqual(int(kb[0]), 3)
        self.assertEqual(int(SB.target_bars(dates, [0], 2, s64)[0]), 2)
        self.assertEqual(int(SB.target_bars(dates, [0], 99, s64)[0]), -1)

    def test_simulate_uses_kb(self):
        o = np.full(30, 100.0); h = o + 1; l = o - 1; c = o.copy()
        r = SB.simulate(o, h, l, c, np.zeros(30), [0], "X3", 0, kb=[3])
        self.assertEqual((int(r["exit_idx"][0]), int(r["reason"][0])), (3, 1))
        r = SB.simulate(o, h, l, c, np.zeros(30), [25], "X2", 0, kb=[-1])
        self.assertEqual((int(r["exit_idx"][0]), int(r["reason"][0])), (29, 3))

    def test_nyse_sessions_drops_thin_dates_and_weekends(self):
        days = [d.date() for d in pd.bdate_range("1990-01-01", "1990-03-30")]
        frames = {}
        for k in range(4):
            dd = [x for x in days if x != dt.date(1990, 2, 19)] if k else days   # 1 of 4 names on 02-19
            df = pd.DataFrame({"open": 10.0, "high": 11.0, "low": 9.0, "close": 10.0, "volume": 1e6},
                              index=pd.DatetimeIndex(dd))
            frames[k] = SB.Sym(f"S{k}", df, 0)
        s = SB.nyse_sessions(frames, None, dt.date(1900, 1, 1), dt.date(1990, 12, 31))
        self.assertNotIn(dt.date(1990, 2, 19), s)
        self.assertIn(dt.date(1990, 2, 20), s)
        self.assertTrue(all(x.weekday() < 5 for x in s))


class TestSessionCalendar(unittest.TestCase):
    def frame(self, dates):
        return pd.DataFrame({"open": 10.0, "high": 11.0, "low": 9.0, "close": 10.0, "volume": 1e6},
                            index=pd.DatetimeIndex(dates))

    def test_nyse_sessions_spy_branch_half_boundary_weekend(self):
        early = [d.date() for d in pd.bdate_range("1992-11-02", "1992-11-30")]
        late = [d.date() for d in pd.bdate_range("1993-02-01", "1993-02-26")]
        half_day, thin_day = dt.date(1992, 11, 10), dt.date(1992, 11, 11)
        sat = dt.date(1992, 11, 14)
        frames = {}
        for k in range(4):
            dd = list(early)
            if k >= 2:
                dd.remove(half_day)          # 2 of 4 names: exactly half the peak -> a session
            if k >= 1:
                dd.remove(thin_day)          # 1 of 4 names -> not a session
            dd.append(sat)                   # every name has a Saturday bar -> still not a session
            dd += [x for x in late if x != dt.date(1993, 2, 10)]   # no name trades 02-10, SPY does
            frames[k] = SB.Sym(f"S{k}", self.frame(sorted(dd)), 0)
        spy = SB.Sym("SPY", self.frame(late), 0)
        s = SB.nyse_sessions(frames, spy, dt.date(1900, 1, 1), dt.date(1993, 12, 31))
        self.assertIn(half_day, s)
        self.assertNotIn(thin_day, s)
        self.assertNotIn(sat, s)
        self.assertEqual([x for x in s if x >= SB.SPY_FIRST], late)      # SPY's dates, verbatim
        self.assertIn(dt.date(1993, 2, 10), s)

    @staticmethod
    def held_up(df):
        """Bars after the gap stay at the gap-day close, well above the stop."""
        px = float(df.iloc[250]["close"])
        for col, m in (("open", 1.0), ("high", 1.01), ("low", 0.995), ("close", 1.0)):
            df.iloc[251:, df.columns.get_loc(col)] = px * m
        return df

    def test_missing_bars_flag_written(self):
        n = 260
        sess = [d.date() for d in pd.bdate_range("2015-01-01", periods=n)]
        df = self.held_up(liquid_frame(n=n, gap_at=250, start="2015-01-01"))
        df = df.drop(df.index[252])                  # AAA has no bar on session 252 (day 2 of the hold)
        d = SB.Sym("AAA", df, 0)
        self.assertTrue(d.sig[250])
        res, _ = SB.run_window({"AAA": d}, sess[0], sess[-1], 0.0, False, sess)
        t = res["X3"][0]
        self.assertEqual(t["exit_date"], sess[255])  # 5th session after day 0, a real bar
        self.assertEqual(t["held"], 4)                # 4 bars ...
        self.assertEqual(t["held_sessions"], 5)       # ... over 5 sessions
        self.assertEqual(t["missing_bars"], 1)
        df2 = self.held_up(liquid_frame(n=n, gap_at=250, start="2015-01-01"))
        res2, _ = SB.run_window({"AAA": SB.Sym("AAA", df2, 0)}, sess[0], sess[-1], 0.0, False, sess)
        self.assertEqual(res2["X3"][0]["missing_bars"], 0)


class TestFinalRehearsal(unittest.TestCase):
    """--final end to end on synthetic bars and a rehearsal window (2017-01-01 -> 2018-12-31), into a
    scratch folder. Proves the log-then-load order, the outputs, the sealed RESULTS section and the
    refusal of a second open, without touching the real sealed window."""

    @staticmethod
    def write_bars(folder, names):
        """Seeded random walks, 2015-06 to 2019-03 (past the window end), with planted 12% gaps; SPY has none."""
        for k, sym in enumerate(names + ["SPY"]):
            rng = np.random.default_rng(100 + k)
            dates = pd.bdate_range("2015-06-01", "2019-03-29")
            n = len(dates)
            c = 40 * np.cumprod(1 + rng.normal(0.0008, 0.012, n))
            o = c * (1 + rng.normal(0, 0.004, n))
            if sym != "SPY":
                for i in range(430 + 7 * k, n, 45):
                    o[i:] *= 1.12                                  # the move holds: level shift from the gap day on
                    c[i:] *= 1.12
            h, l = np.maximum(o, c) * 1.008, np.minimum(o, c) * 0.992
            pd.DataFrame({"open": o, "high": h, "low": l, "close": c, "volume": 1e6}, index=dates).to_csv(
                folder / f"{sym}.csv")

    def test_rehearse(self):
        tmp = Path(tempfile.mkdtemp())
        saved = (SB.OUT, SB.SEALED_LOG, SB.RESULTS, SB.SEALED_START, SB.SEALED_END, SB.universe, SB.DATA)
        SB.DATA = tmp / "daily"
        SB.DATA.mkdir()
        SB.OUT, SB.SEALED_LOG, SB.RESULTS = tmp, tmp / "sealed_open.log", tmp / "RESULTS_SWING.md"
        SB.SEALED_START, SB.SEALED_END = dt.date(2017, 1, 1), dt.date(2018, 12, 31)
        names = [f"S{k}" for k in range(8)]
        self.write_bars(SB.DATA, names)
        SB.universe = lambda: names
        SB.RESULTS.write_text("# Swing gap-up backtest: BUILD window results (amendment A1)\n\nbuild page body\n")
        try:
            import report
            s = SB.run(final=True)
            self.assertEqual(s["end"], "2018-12-31")               # the files run into 2019: cut at the window end
            self.assertGreater(s["exits"]["X1"]["trades"], 30)
            report.write_sealed(report.load_summary("sealed"))
            page = SB.RESULTS.read_text()
            self.assertIn("build page body", page)
            self.assertIn(report.SEALED_H, page)
            self.assertIn("### Verdict (binding, A1.4)", page)
            self.assertIn("96.7th", page)
            self.assertIn("empty same-year control pool", page)
            report.write_sealed(report.load_summary("sealed"))     # re-render replaces, never duplicates
            self.assertEqual(SB.RESULTS.read_text().count(report.SEALED_H), 1)
            log = SB.SEALED_LOG.read_text().splitlines()
            self.assertEqual(len(log), 1)
            self.assertIn("SWING_SEALED", log[0])
            for f_ in ("sealed_summary.json", "sealed_trades_X1.csv", "sealed_control_means.json"):
                self.assertTrue((tmp / f_).exists(), f_)
            with self.assertRaises(SystemExit):
                SB.run(final=True)
        finally:
            SB.OUT, SB.SEALED_LOG, SB.RESULTS, SB.SEALED_START, SB.SEALED_END, SB.universe, SB.DATA = saved


if __name__ == "__main__":
    unittest.main()
