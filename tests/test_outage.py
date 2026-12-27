"""Outage or thin name? Scanner A's rules for a missing prior-day bar and for missing premarket bars. No network: Schwab calls are mocked."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pandas as pd

import config as C
import notify
import scanner_a
import schwab_data as S
import universe
from helpers import DAY, bars, daily, ts


def fr(idx, vol):
    return pd.DataFrame({"open": 100.0, "high": 100.0, "low": 100.0, "close": 100.0, "volume": float(vol)}, index=idx)


class Run(unittest.TestCase):
    def run_live(self, frames, bars_by=None, now="08:30"):
        rows = [{"symbol": s, "schwab_symbol": s, "market_cap": 5e9} for s in frames]
        t = ts(DAY, now).to_pydatetime()
        q = {s: {"last": 110.0, "prev_close": 100.0, "regular_last": 100.0, "quote_time": t,
                 "trade_time": ts(DAY, "08:00").to_pydatetime()} for s in frames}
        bars_by = bars_by or {}
        sent, state = [], {}
        with tempfile.TemporaryDirectory() as d, mock.patch.object(C, "DATA", Path(d)), \
                mock.patch.object(C, "DRY", False), mock.patch.object(universe, "load", lambda: rows), \
                mock.patch.object(S, "quotes", lambda syms: q), \
                mock.patch.object(S, "daily_cached", lambda s, day: frames[s]), \
                mock.patch.object(S, "intraday", lambda s, a, b: bars_by.get(s, scanner_a.bars_empty())), \
                mock.patch.object(notify, "send", lambda txt, *a, **k: sent.append(txt)):
            note = scanner_a.run_live(t, state, lambda *_: None)
            doc = scanner_a.load(DAY)
        return note, sent, state, doc


PM_OK = bars(DAY, [("08:00", 100, 111, 100, 110, 30000)])


class TestMissingPriorDayBar(Run):
    def test_sparse_name_is_info_liquid_missing_bar_is_failed(self):
        full = daily(250).index
        note, sent, _, doc = self.run_live({"AAA": fr(full, 1e6), "THN/B": fr(full[:-1:7], 100),
                                            "LIQ": fr(full[:-1], 1e6)},
                                           {s: PM_OK for s in ("AAA", "THN/B", "LIQ")})
        fails = [x for x in sent if "daily bar" in x]
        self.assertEqual(len(fails), 1)
        self.assertIn("LIQ", fails[0])
        self.assertNotIn("THN/B", fails[0])
        self.assertIn("info: 1 thin daily history, no prior-day bar (THN/B)", note)
        self.assertEqual(doc["thin_daily_history"], ["THN/B"])

    def test_empty_or_cut_short_liquid_history_still_failed(self):
        full = daily(250).index
        for frame in (pd.DataFrame(columns=["close", "volume"]), fr(full[:-40], 5e5)):
            note, sent, _, _ = self.run_live({"AAA": fr(full, 1e6), "LIQ": frame}, {s: PM_OK for s in ("AAA", "LIQ")})
            fails = [x for x in sent if "daily bar" in x]
            self.assertEqual(len(fails), 1)
            self.assertIn("LIQ", fails[0])
            self.assertNotIn("thin daily history", note)


class TestNoPremarketBars(Run):
    def frames(self, n):
        full = daily(250).index
        return {f"S{i}": fr(full, 1e6) for i in range(n)}

    def test_few_names_without_bars_is_an_info_note(self):
        f = self.frames(10)
        bars_by = {s: PM_OK for s in list(f)[:7]}                    # 3/10 without premarket bars
        note, sent, state, doc = self.run_live(f, bars_by)
        self.assertEqual([x for x in sent if "premarket bars" in x], [])
        self.assertIn("info: 3 no premarket bars (odd-lot prints only?): S7, S8, S9", note)
        self.assertEqual(doc["no_bars"], ["S7", "S8", "S9"])
        self.assertNotIn("scanner_a|no_bars_outage", state.get("failed", {}))

    def test_most_names_without_bars_is_failed(self):
        f = self.frames(10)
        bars_by = {s: PM_OK for s in list(f)[:4]}                    # 6/10 = 60% > 50%
        note, sent, state, doc = self.run_live(f, bars_by)
        fails = [x for x in sent if "premarket bars" in x]
        self.assertEqual(len(fails), 1)
        self.assertIn("6/10 gap candidates (60% &gt; 50%) with no premarket bars", fails[0])
        self.assertIn("scanner_a|no_bars_outage", state["failed"])
        self.assertIn("FAILED 6/10 no bars", note)
        self.assertEqual(doc["no_bars"], ["S4", "S5", "S6", "S7", "S8", "S9"])   # still listed

    def test_most_names_without_bars_but_control_has_bars_is_info(self):
        # many thin names can lack bars on one day: the liquid control rules out an outage
        f = self.frames(10)
        bars_by = {s: PM_OK for s in list(f)[:4]}                    # 6/10 without bars, as the FAILED case
        bars_by[C.NO_BARS_CONTROL_SYMBOL] = PM_OK
        note, sent, state, doc = self.run_live(f, bars_by)
        self.assertEqual([x for x in sent if "premarket bars" in x], [])
        self.assertNotIn("scanner_a|no_bars_outage", state.get("failed", {}))
        self.assertIn("info: 6 no premarket bars (SPY has bars: thin names, not an outage)", note)
        self.assertNotIn("FAILED", note)
        self.assertIs(doc["no_bars_control_ok"], True)

    def test_control_empty_keeps_failed_and_is_recorded(self):
        f = self.frames(10)
        bars_by = {s: PM_OK for s in list(f)[:4]}                    # SPY not in bars_by: empty, a real outage
        note, sent, state, doc = self.run_live(f, bars_by)
        self.assertIn("FAILED 6/10 no bars", note)
        self.assertIs(doc["no_bars_control_ok"], False)

    def test_control_error_keeps_failed(self):
        f = self.frames(10)
        bars_by = {s: PM_OK for s in list(f)[:4]}

        def intraday(s, a, b):
            if s == C.NO_BARS_CONTROL_SYMBOL:
                raise ConnectionError("schwab down")
            return bars_by.get(s, scanner_a.bars_empty())
        with mock.patch.object(S, "intraday", intraday):
            rows = [{"symbol": x, "schwab_symbol": x, "market_cap": 5e9} for x in f]
            t = ts(DAY, "08:30").to_pydatetime()
            q = {x: {"last": 110.0, "prev_close": 100.0, "regular_last": 100.0, "quote_time": t,
                     "trade_time": ts(DAY, "08:00").to_pydatetime()} for x in f}
            sent, state = [], {}
            with tempfile.TemporaryDirectory() as d, mock.patch.object(C, "DATA", Path(d)), \
                    mock.patch.object(C, "DRY", False), mock.patch.object(universe, "load", lambda: rows), \
                    mock.patch.object(S, "quotes", lambda syms: q), \
                    mock.patch.object(S, "daily_cached", lambda x, day: f[x]), \
                    mock.patch.object(notify, "send", lambda txt, *a, **k: sent.append(txt)):
                note = scanner_a.run_live(t, state, lambda *_: None)
                doc = scanner_a.load(DAY)
        self.assertIn("FAILED 6/10 no bars", note)
        self.assertIs(doc["no_bars_control_ok"], False)

    def test_control_not_asked_when_no_names_miss_bars(self):
        f = self.frames(3)
        note, sent, state, doc = self.run_live(f, {s: PM_OK for s in f})
        self.assertIsNone(doc["no_bars_control_ok"])

    def test_threshold_pure(self):
        self.assertIsNone(scanner_a.no_bars_outage(["A"] * 6, 10, control_ok=True))   # control has bars
        self.assertIsNotNone(scanner_a.no_bars_outage(["A"] * 6, 10, control_ok=False))
        self.assertEqual(C.NO_BARS_CONTROL_SYMBOL, "SPY")
        self.assertIsNone(scanner_a.no_bars_outage([], 10))
        self.assertIsNone(scanner_a.no_bars_outage(["A"] * 14, 96))        # 15%
        self.assertIsNone(scanner_a.no_bars_outage(["A"] * 15, 50))        # 30%
        self.assertIsNone(scanner_a.no_bars_outage(["A"] * 5, 10))         # exactly 50%: not above
        self.assertIsNotNone(scanner_a.no_bars_outage(["A"] * 6, 10))
        self.assertIsNone(scanner_a.no_bars_outage(["A"], 1))             # small-N floor
        self.assertIsNone(scanner_a.no_bars_outage(["A", "B"], 3))
        self.assertIsNotNone(scanner_a.no_bars_outage(["A", "B", "C"], 4))
        self.assertEqual(C.NO_BARS_OUTAGE_SHARE, 0.50)
        self.assertEqual(C.NO_BARS_OUTAGE_MIN_NAMES, 3)

    def test_no_trade_today_names_leave_the_denominator(self):
        # 4 traded-today candidates, 3 without bars (75%) + 6 after-hours movers with no trade today:
        # over all 10 it would read 30%; over the 4 that traded it is an outage
        f = self.frames(10)
        t_old = ts(DAY, "08:00").to_pydatetime().replace(day=DAY.day - 1)
        rows = [{"symbol": s, "schwab_symbol": s, "market_cap": 5e9} for s in f]
        t = ts(DAY, "08:30").to_pydatetime()
        q = {s: {"last": 110.0, "prev_close": 100.0, "regular_last": 100.0, "quote_time": t,
                 "trade_time": ts(DAY, "08:00").to_pydatetime() if i < 4 else t_old} for i, s in enumerate(f)}
        sent, state = [], {}
        with tempfile.TemporaryDirectory() as d, mock.patch.object(C, "DATA", Path(d)), \
                mock.patch.object(C, "DRY", False), mock.patch.object(universe, "load", lambda: rows), \
                mock.patch.object(S, "quotes", lambda syms: q), \
                mock.patch.object(S, "daily_cached", lambda s, day: f[s]), \
                mock.patch.object(S, "intraday", lambda s, a, b: PM_OK if s == "S0" else scanner_a.bars_empty()), \
                mock.patch.object(notify, "send", lambda txt, *a, **k: sent.append(txt)):
            note = scanner_a.run_live(t, state, lambda *_: None)
        self.assertIn("FAILED 3/4 no bars", note)
        self.assertIn("scanner_a|no_bars_outage", state["failed"])
        self.assertEqual(C.PM_MIN_VOLUME, 20_000)


if __name__ == "__main__":
    unittest.main()
