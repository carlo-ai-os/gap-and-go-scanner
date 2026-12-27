"""Phone layout of the Telegram messages: gapper list, end-of-day block, FAILED and daily messages. No network."""
import datetime as dt
import unittest

import config as C
import health
import scanner_a
import score_eod
from helpers import DAY


def row(sym, rs, r, status="ok", base=0.1, rnd=0.05):
    return {"symbol": sym, "rule_set": rs, "r_net": r, "status": status, "r_baseline_net": base,
            "r_random_mean": rnd, "over_daily_cap": False, "ema_warmup_sessions": 20}


class TestEodBlock(unittest.TestCase):
    def test_no_alerts(self):
        self.assertEqual(score_eod.eod_block(DAY, []), "No gap and go alerts today.")

    def test_one_line_per_alert_then_totals(self):
        rows = [row("AAA", "swing-trail", 0.41), row("BBB", "swing-trail", -0.05),
                row("AAA", "EMA-trail", 0.30), row("BBB", "EMA-trail", -0.06)]
        lines = score_eod.eod_block(DAY, rows).split("\n")
        self.assertEqual(lines[0], "✅ <b>AAA</b>  swing-trail +0.41R  ·  EMA-trail +0.30R")
        self.assertEqual(lines[1], "❌ <b>BBB</b>  swing-trail -0.05R  ·  EMA-trail -0.06R")
        self.assertEqual(lines[2], "")
        self.assertEqual(lines[3], "<b>Total</b>  swing-trail +0.36R (avg +0.18R)")
        self.assertEqual(lines[4], "<b>Total</b>  EMA-trail +0.24R (avg +0.12R)")
        self.assertIn("random entries avg +0.05R", lines[5])

    def test_unscored_row_shows_its_status(self):
        rows = [row("AAA", "swing-trail", None, status="data_error x"), row("AAA", "EMA-trail", 0.2)]
        self.assertTrue(score_eod.eod_block(DAY, rows).startswith("➖ <b>AAA</b>  swing-trail data_error x"))

    def test_daily_line_wraps_the_block(self):
        t = health.daily_line(DAY, 6812, 9, 1, "BODY")
        self.assertTrue(t.startswith("📊 <b>Day summary</b>"))
        self.assertIn("Scanned 6,812  ·  9 gappers  ·  1 alert\n\nBODY", t)


class TestGapperList(unittest.TestCase):
    def g(self, sym, gap, vol):
        return {"symbol": sym, "gap_pct": gap, "price": 12.5, "pm_volume": vol, "pm_high": 13.0}

    def test_table_in_pre_with_volume_units(self):
        t = scanner_a.list_text([self.g("ABC", 15.2, 18_000_000), self.g("XY", 4.0, 250_000)],
                                DAY, "09:00", 7000)
        self.assertTrue(t.startswith("📋 <b>Gappers 09:00 ET</b>"))
        self.assertIn("<pre>", t)
        self.assertIn("ABC    +15.2%    12.50  18.0M", t)
        self.assertIn("XY      +4.0%    12.50   250K", t)

    def test_empty_and_overflow(self):
        self.assertIn("No gappers today.", scanner_a.list_text([], DAY, "09:00", 10))
        many = [self.g(f"S{i}", 5.0, 1e6) for i in range(C.LIST_SHOW_TOP + 3)]
        self.assertIn("+3 more", scanner_a.list_text(many, DAY, "09:00", 10))


class TestFailedText(unittest.TestCase):
    def test_heading_then_reason(self):
        self.assertEqual(health.failed_text("calendar", "a<b"), "🔴 <b>FAILED</b> · calendar\na&lt;b")

    def test_failed_sends_the_new_layout_once(self):
        from unittest import mock
        import notify
        sent = []
        now = dt.datetime(2026, 11, 25, 10, 0)
        with mock.patch.object(notify, "send", lambda t, *a, **k: sent.append(t)):
            st = {}
            health.failed(st, "scanner_a", "no bars", now)
            health.failed(st, "scanner_a", "no bars", now)
        self.assertEqual(sent, ["🔴 <b>FAILED</b> · scanner_a\nno bars"])


if __name__ == "__main__":
    unittest.main()
