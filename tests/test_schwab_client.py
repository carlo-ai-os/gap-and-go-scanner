"""Schwab login settings, the refresh-token keeper, and the schedule template. No network."""
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import config as C
import schedule
import schwab_client as SC


class Env(unittest.TestCase):
    """Runs with only the given SCHWAB_* variables set; a real .env is never read."""

    def setUp(self):
        clean = {k: v for k, v in os.environ.items() if not k.startswith("SCHWAB_")}
        for p in (mock.patch.dict(os.environ, clean, clear=True), mock.patch.object(C, "load_env", lambda: None)):
            p.start()
            self.addCleanup(p.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.token = Path(self.tmp.name) / "token.json"


class TestSettings(Env):
    def test_defaults(self):
        s = SC.settings()
        self.assertIsNone(s["api_key"])
        self.assertEqual(s["callback_url"], SC.DEFAULT_CALLBACK_URL)
        self.assertEqual(s["token_path"], (C.HERE / "token.json").resolve())

    def test_missing_keys_and_missing_token_name_the_fix(self):
        with self.assertRaises(SC.SchwabClientError) as e:
            SC.get_client()
        self.assertIn(".env.example", str(e.exception))
        os.environ.update(SCHWAB_API_KEY="k", SCHWAB_APP_SECRET="s", SCHWAB_TOKEN_PATH=str(self.token))
        with self.assertRaises(SC.SchwabClientError) as e:
            SC.get_client()
        self.assertIn("schwab_client.py --login", str(e.exception))

    def test_unreadable_token_is_a_stale_login_and_leaks_nothing(self):
        os.environ.update(SCHWAB_API_KEY="k", SCHWAB_APP_SECRET="s", SCHWAB_TOKEN_PATH=str(self.token))
        self.token.write_text('{"not a token": "private-value"')
        with self.assertRaises(SC.StaleTokenError) as e:
            SC.get_client()
        self.assertNotIn("private-value", str(e.exception))


class TestRefreshToken(Env):
    def client(self, token):
        return SimpleNamespace(session=SimpleNamespace(token=token))

    def test_already_on_disk(self):
        self.token.write_text(json.dumps({"token": {"refresh_token": "r"}}))
        before = self.token.read_text()
        self.assertEqual(SC.persist_refresh_token_if_missing(self.client({}), self.token), "ok-on-disk")
        self.assertEqual(self.token.read_text(), before)

    def test_recovered_from_the_session(self):
        self.token.write_text(json.dumps({"creation_timestamp": 5, "token": {"access_token": "a"}}))
        st = SC.persist_refresh_token_if_missing(self.client({"access_token": "a", "refresh_token": "r"}), self.token)
        self.assertEqual(st, "recovered")
        doc = json.loads(self.token.read_text())
        self.assertEqual((doc["creation_timestamp"], doc["token"]["refresh_token"]), (5, "r"))
        self.assertEqual(stat.S_IMODE(os.stat(self.token).st_mode), 0o600)

    def test_not_issued(self):
        self.token.write_text(json.dumps({"token": {"access_token": "a"}}))
        self.assertEqual(SC.persist_refresh_token_if_missing(self.client({"access_token": "a"}), self.token),
                         "not-in-session")
        self.assertEqual(SC.persist_refresh_token_if_missing(object(), self.token), "no-session")

    def test_login_asks_for_the_readonly_scope(self):
        import schwab.auth as A
        with mock.patch.object(A, "OAuth2Client", A.OAuth2Client):
            SC.patch_auth_scope("readonly")
            patched = A.OAuth2Client
            SC.patch_auth_scope("readonly")
            self.assertIs(A.OAuth2Client, patched)                 # patching twice changes nothing
            self.assertEqual(patched("k", redirect_uri="https://127.0.0.1:8182").scope, "readonly")


class TestScheduleTemplate(unittest.TestCase):
    def test_placeholders_are_filled(self):
        p = schedule.load_template("/opt/py & co/python3", Path("/srv/scanner"))
        self.assertEqual(p["ProgramArguments"][0], "/opt/py & co/python3")
        self.assertNotIn("__", json.dumps(p, default=str))
        self.assertEqual(p["Label"], schedule.LABEL)
        self.assertEqual(p["WorkingDirectory"], "/srv/scanner")


if __name__ == "__main__":
    unittest.main()
