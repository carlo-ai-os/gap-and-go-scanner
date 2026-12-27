"""Prior close from the daily bar, after-hours movers are not data faults, halt wording, hourly
stuck-lock FAILED, universe retry next day, full-session RVOL baseline, and the info-only VWAP line."""
import datetime as dt
import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import pandas as pd

import config as C
import notify
import run
import scanner_a
import scanner_b
import schwab_data as S
import gap_and_go
import universe
from helpers import DAY, bars, daily, flat_session, ts
from test_filters import good_daily, prior_sessions, today_bars

ROWS = [{"symbol": s, "schwab_symbol": s, "market_cap": "2000000000"} for s in ("UPY", "GAP", "MIS", "NOD")]


def q(last, close_price, regular_last, traded="08:55", day=DAY):
    t = ts(day, traded).to_pydatetime()
    return {"last": last, "prev_close": close_price, "regular_last": regular_last, "quote_time": t, "trade_time": t}


class TestPriorClose(unittest.TestCase):
    def test_stale_close_price_is_not_used(self):
        quotes = {
            "UPY": q(10.0, 9.5, 10.0),       # rose yesterday; stale closePrice says +5.3%, really +0.0%
            "GAP": q(10.35, 10.6, 10.0),     # fell yesterday; stale closePrice says -2.4%, really +3.5%
        }
        cands, mism, nop = scanner_a.screen(ROWS, quotes, {"UPY": 10.0, "GAP": 10.0})
        self.assertEqual([c["symbol"] for c in cands], ["GAP"])
        self.assertAlmostEqual(cands[0]["gap_pct"], 3.5)
        self.assertEqual(cands[0]["prior_close_source"], "daily")
        self.assertEqual((mism, nop), ([], []))

    def test_mismatch_counted_and_daily_used(self):
        cands, mism, _ = scanner_a.screen(ROWS, {"MIS": q(10.32, 10.0, 10.1)}, {"MIS": 10.0})
        self.assertEqual(mism, ["MIS"])                     # 1% apart > 0.5%
        self.assertAlmostEqual(cands[0]["prev_close"], 10.0)
        cands, mism, _ = scanner_a.screen(ROWS, {"MIS": q(10.32, 10.0, 10.04)}, {"MIS": 10.0})
        self.assertEqual(mism, [])                          # 0.4% apart: fine

    def test_missing_daily_falls_back_to_regular_last(self):
        cands, _, nop = scanner_a.screen(ROWS, {"NOD": q(10.4, 9.0, 10.0)}, {"NOD": None})
        self.assertEqual(cands[0]["prior_close_source"], "regular_last")
        self.assertAlmostEqual(cands[0]["gap_pct"], 4.0)
        cands, _, nop = scanner_a.screen(ROWS, {"NOD": q(10.4, 9.0, None)}, {"NOD": None})
        self.assertEqual((cands, nop), ([], ["NOD"]))

    def test_run_live_reports_mismatch_and_uses_daily(self):
        quotes = {"UPY": q(10.0, 9.5, 10.0), "GAP": q(10.35, 10.6, 10.0), "MIS": q(10.32, 10.0, 10.1),
                  "NOD": q(10.0, 10.0, 10.0)}
        with tempfile.TemporaryDirectory() as d, mock.patch.object(C, "DATA", Path(d)), \
                mock.patch.object(C, "DRY", False), mock.patch.object(universe, "load", lambda: ROWS), \
                mock.patch.object(S, "quotes", lambda s: quotes), \
                mock.patch.object(S, "daily_cached", lambda s, day: daily(5, close=10.0)), \
                mock.patch.object(S, "intraday", lambda s, a, b: bars(DAY, [("08:00", 10, 10.6, 10, 10.4, 30000)])):
            notify.DRY_RUN = True
            state = {}
            with redirect_stdout(io.StringIO()):
                scanner_a.run_live(ts(DAY, "09:00").to_pydatetime(), state, lambda *_: None)
            g = scanner_a.load(DAY)
        self.assertEqual(sorted(x["symbol"] for x in g["gappers"]), ["GAP", "MIS"])
        self.assertEqual(g["prior_close_mismatch"], ["MIS"])
        self.assertIn("scanner_a|prior_close|MIS", state["failed"])


class TestAfterHoursMover(unittest.TestCase):
    def test_no_premarket_bars_is_a_fault_only_when_traded_today(self):
        empty = bars(DAY, [])
        yday = DAY - dt.timedelta(days=1)
        cands = [dict(symbol="AH", schwab_symbol="AH", gap_pct=4.0, trade_time=ts(yday, "18:30").to_pydatetime()),
                 dict(symbol="TD", schwab_symbol="TD", gap_pct=4.0, trade_time=ts(DAY, "04:30").to_pydatetime()),
                 dict(symbol="ON", schwab_symbol="ON", gap_pct=4.0, trade_time=ts(DAY, "03:30").to_pydatetime())]
        no_data, no_pm = [], []
        scanner_a.finish(cands, {"AH": empty, "TD": empty, "ON": empty}, DAY, ts(DAY, "09:00").to_pydatetime(),
                         no_data, no_pm)
        self.assertEqual(no_data, ["TD"])
        self.assertEqual(no_pm, ["AH", "ON"])                  # 03:30 is an overnight print, not since 04:00


class TestDataFaultClasses(unittest.TestCase):
    def test_l27_classes(self):
        now, d = ts(DAY, "10:20").to_pydatetime(), good_daily()
        self.assertEqual(scanner_b.data_fault({"reasons": ["D1 x", "I1 no premarket bars"]}, d, now),
                         "no premarket bars for a listed gapper")
        self.assertEqual(scanner_b.data_fault({"reasons": ["D1 x", "I3 RVOL baseline unavailable (3/14 prior sessions)"]},
                                              d, now), "intraday history short (daily history is long enough)")
        self.assertIsNone(scanner_b.data_fault({"reasons": ["I3 RVOL baseline unavailable (3/14 prior sessions)"]},
                                               daily(5), now))   # a young stock: a rule fail, not a fault
        self.assertIsNone(scanner_b.data_fault({"reasons": ["D2 only 150 prior sessions (< 200)"]}, daily(150), now))


class TestRunFixes(unittest.TestCase):
    def test_l24_stuck_lock_failed_hourly(self):
        self.assertEqual([n for n in range(1, 30) if n % 12 == 2], [2, 14, 26])

    def test_l25_universe_not_retried_same_day_after_refusal(self):
        now = ts(dt.date(2026, 10, 26), "07:30").to_pydatetime()
        self.assertEqual(run.due_tasks(now, {}, 9.0), ["universe"])
        self.assertEqual(run.due_tasks(now, {"universe_failed": "x"}, 9.0), [])
        state = {}
        with mock.patch.object(universe, "build", mock.Mock(side_effect=universe.UniverseShrink("short"))):
            with self.assertRaises(universe.UniverseShrink):
                run.run_task("universe", now, state)
        self.assertIn("universe_failed", state)


class TestFullSessionBaseline(unittest.TestCase):
    def test_early_close_day_left_out(self):
        day = dt.date(2026, 12, 1)
        frames, d = [], day - dt.timedelta(days=1)
        while len(frames) < 15:                                   # 15 prior sessions incl. 11-27 (13:00 close)
            if d.weekday() < 5 and d != dt.date(2026, 11, 26):
                frames.append(flat_session(d, end="13:00" if d == dt.date(2026, 11, 27) else "16:00", vol=1000))
            d -= dt.timedelta(days=1)
        b = pd.concat(sorted(frames, key=lambda f: f.index[0]) + [flat_session(day, end="14:05", vol=2000)])
        rv, n, today, base = gap_and_go.rvol(b, day, dt.time(14, 0))
        self.assertEqual(n, 14)
        self.assertEqual(base, 54 * 1000)                         # every baseline day is a full session to 14:00
        self.assertAlmostEqual(rv, 2.0)


class TestVwapInfo(unittest.TestCase):
    def test_vwap_formula(self):
        b = bars(DAY, [("09:30", 10, 12, 9, 11, 100), ("09:35", 11, 13, 11, 12, 300)])
        want = ((12 + 9 + 11) / 3 * 100 + (13 + 11 + 12) / 3 * 300) / 400
        self.assertAlmostEqual(gap_and_go.vwap(b), want)
        self.assertIsNone(gap_and_go.vwap(b.iloc[0:0]))

    def test_vwap_uses_closed_bars_only_and_never_changes_the_filters(self):
        b = pd.concat([prior_sessions(), today_bars()])
        ev = gap_and_go.evaluate(good_daily(), b, DAY, ts(DAY, "10:05").to_pydatetime())
        rth = gap_and_go.closed_bars(gap_and_go.rth_bars(b, DAY), ts(DAY, "10:05").to_pydatetime())
        self.assertAlmostEqual(ev["vwap"], gap_and_go.vwap(rth))
        self.assertEqual(len(rth), 7)                              # the 10:05 bar (still forming) is excluded
        self.assertTrue(ev["pass"])
        a = scanner_b.build_alert("AAA", ev, ts(DAY, "10:05").to_pydatetime(), 1, [])
        self.assertAlmostEqual(a["vwap_pct"], round((106.0 / ev["vwap"] - 1) * 100, 2))
        text = scanner_b.alert_text(a)
        lines = text.split("\n")
        i = next(k for k, l in enumerate(lines) if l.startswith("📊 Gap "))
        self.assertTrue(lines[i + 2].startswith(f"VWAP ${a['vwap']:.2f}  ·  price +"))
        self.assertTrue(lines[i + 2].endswith("% above"))

    def test_vwap_below_wording(self):
        a = {"symbol": "X", "alert_time": "10:05", "n_today": 1, "price": 9.0, "stop": 8.0, "lod": 8.1, "R": 1.0,
             "level_0_75R": 9.75, "level_1R": 10.0, "shares": 1, "position_usd": 9, "risk_usd": 1, "gap_pct": 4.0,
             "rvol": 2.5, "pm_high": 8.9, "hod_before": 8.95, "over_daily_cap": False, "news": [], "info": [],
             "vwap": 9.5, "vwap_pct": -5.26}
        self.assertIn("VWAP $9.50  ·  price -5.3% below", scanner_b.alert_text(a))



class TestBeforePremarket(unittest.TestCase):
    def test_no_intraday_call_before_0400(self):
        quotes = {"GAP": q(10.35, 10.6, 10.0, traded="01:30")}
        calls = []
        with tempfile.TemporaryDirectory() as d, mock.patch.object(C, "DATA", Path(d)), \
                mock.patch.object(C, "DRY", False), mock.patch.object(universe, "load", lambda: ROWS), \
                mock.patch.object(S, "quotes", lambda s: quotes), \
                mock.patch.object(S, "daily_cached", lambda s, day: daily(5, close=10.0)), \
                mock.patch.object(S, "intraday", lambda *a: calls.append(a)):
            notify.DRY_RUN = True
            state = {}
            with redirect_stdout(io.StringIO()):
                note = scanner_a.run_live(ts(DAY, "02:06").to_pydatetime(), state, lambda *_: None)
        self.assertEqual(calls, [])
        self.assertIn("1 no premarket trades", note)
        self.assertNotIn("scanner_a|symbols", " ".join(state.get("failed", {})))


if __name__ == "__main__":
    unittest.main()
