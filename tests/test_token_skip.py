"""When scanner A was skipped for a lapsed Schwab login, scanner B sends one plain message for the
day instead of a FAILED every run. Any other missing gappers
file still raises. No network."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import config as C
import notify
import scanner_b
from helpers import DAY, ts


class TestTokenSkip(unittest.TestCase):
    def call(self, state, n=1):
        sent, notes = [], []
        t = ts(DAY, "10:05").to_pydatetime()
        with tempfile.TemporaryDirectory() as d, mock.patch.object(C, "DATA", Path(d)), \
                mock.patch.object(C, "DRY", False), \
                mock.patch.object(notify, "send", lambda txt, *a, **k: sent.append(txt)):
            for _ in range(n):
                notes.append(scanner_b.run_live(t, state, lambda *_: None))
        return sent, notes

    def test_token_skip_sends_one_plain_message_per_day(self):
        state = {"scanner_a_skipped": "token"}
        sent, notes = self.call(state, n=3)
        self.assertEqual(len(sent), 1)
        self.assertIn("No scan today", sent[0])
        self.assertNotIn("FAILED", sent[0])
        self.assertEqual(notes, ["scanner_b skipped: no gappers (A skipped: Schwab login)"] * 3)
        self.assertEqual(state["b_no_list_notified"], DAY.isoformat())

    def test_flag_set_but_a_wrote_a_file_scans_normally(self):
        # login renewed before 09:25: A ran later and wrote the list, so B must not take the skip path
        import scanner_a
        state = {"scanner_a_skipped": "token"}
        with mock.patch.object(scanner_a, "load", lambda day: {"gappers": []}), \
                mock.patch.object(scanner_b.econ_calendar, "all_events", lambda: ([], "test")), \
                mock.patch.object(scanner_b.econ_calendar, "covered_weeks", lambda: set()):
            sent, notes = self.call(state)
        self.assertEqual(sent, [])
        self.assertTrue(notes[0].startswith("scanner_b 0 checked"))
        self.assertNotIn("b_no_list_notified", state)

    def test_missing_file_without_the_flag_still_raises(self):
        with self.assertRaises(RuntimeError):
            self.call({})


class TestRunSetsFlag(unittest.TestCase):
    def test_token_gate_skip_during_scanner_a_sets_the_flag(self):
        import argparse
        import market_calendar as M
        import run
        import universe
        t = ts(DAY, "08:30").to_pydatetime()
        with tempfile.TemporaryDirectory() as d, mock.patch.object(C, "DATA", Path(d)), \
                mock.patch.object(C, "LOGS", Path(d)), mock.patch.object(run, "RUNLOG", Path(d) / "run.log"), \
                mock.patch.object(M, "now_et", lambda: t), mock.patch.object(M, "is_trading_day", lambda day: True), \
                mock.patch.object(universe, "age_days", lambda: 1.0), \
                mock.patch.object(run, "token_gate", lambda *a: False):
            rc = run.live(argparse.Namespace(dry_run=False, task=None))
            state = run.load_state(DAY, False)
        self.assertEqual(rc, 2)
        self.assertEqual(state.get("scanner_a_skipped"), "token")


if __name__ == "__main__":
    unittest.main()
