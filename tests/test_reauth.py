"""Re-auth reminder: context save/load, staleness, message text, URL building (network mocked)."""
import datetime as dt
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import reauth_finish
import reauth_reminder as RR

NOW = dt.datetime(2026, 10, 26, 0, 0, tzinfo=dt.timezone.utc)


class TestContext(unittest.TestCase):
    def test_save_load_roundtrip_and_mode(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "data" / "reauth_context.json"
            RR.save_context(p, "st4te", "https://127.0.0.1:8182", NOW)
            self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o600)
            ctx = RR.load_context(p, NOW + dt.timedelta(hours=2))
            self.assertEqual((ctx["state"], ctx["callback_url"]), ("st4te", "https://127.0.0.1:8182"))

    def test_stale_context(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "c.json"
            RR.save_context(p, "s", "https://127.0.0.1:8182", NOW)
            with self.assertRaises(RR.ContextError) as e:
                RR.load_context(p, NOW + dt.timedelta(hours=169))
            self.assertIn("reauth_reminder.py --now", str(e.exception))

    def test_missing_and_corrupt_context(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "c.json"
            with self.assertRaises(RR.ContextError) as e:
                RR.load_context(p, NOW)
            self.assertIn("--now", str(e.exception))
            p.write_text("{not json")
            with self.assertRaises(RR.ContextError):
                RR.load_context(p, NOW)

    def test_finish_with_missing_context_says_run_now(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(RR, "CONTEXT", Path(d) / "none.json"):
            with self.assertRaises(RR.ContextError) as e:
                reauth_finish.finish("https://127.0.0.1:8182/?code=x&state=y", NOW)
            self.assertIn("reauth_reminder.py --now", str(e.exception))


class TestMessage(unittest.TestCase):
    def test_text(self):
        m = RR.message(5.4, "https://api.schwabapi.com/v1/oauth/authorize?client_id=K&scope=readonly&state=S")
        self.assertIn("token age 5.4 days", m)
        self.assertIn('href="https://api.schwabapi.com/v1/oauth/authorize?client_id=K&amp;scope=readonly&amp;state=S"', m)
        self.assertIn("127.0.0.1 page that shows an error. That is expected", m)
        self.assertIn(" &amp;&amp; ", m)                                        # commands are escaped for Telegram HTML
        self.assertIn("reauth_finish.py", m)
        self.assertIn("schwab_client.py --login", m)
        self.assertIn("&lt;paste the 127.0.0.1 address you land on&gt;", m)
        self.assertIn("token age unknown", RR.message(None, "https://x"))

    def test_make_login_uses_readonly_scope(self):
        url, state = RR.make_login("APPKEY", "https://127.0.0.1:8182")      # local URL build, no network
        self.assertTrue(url.startswith(RR.AUTHORIZE_URL))
        self.assertIn("scope=readonly", url)
        self.assertIn(f"state={state}", url)
        self.assertIn("redirect_uri=https%3A%2F%2F127.0.0.1%3A8182", url)

    def test_make_login_factory_mock(self):
        fake = mock.Mock()
        fake.return_value.create_authorization_url.return_value = ("https://u", "s")
        self.assertEqual(RR.make_login("k", "cb", client_factory=fake), ("https://u", "s"))
        fake.assert_called_once_with("k", "cb")


if __name__ == "__main__":
    unittest.main()
