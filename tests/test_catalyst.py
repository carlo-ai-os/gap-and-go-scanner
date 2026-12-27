"""The catalyst line. HTTP is mocked: the saved responses in fixtures/exa have the shape Exa returns, with
made-up companies and links. No network, no key."""
import contextlib
import copy
import io
import json
import time
import unittest
from pathlib import Path
from unittest import mock

import pandas as pd
import requests

import catalyst
import config as C
import econ_calendar
import notify
import scanner_a
import scanner_b
import schwab_data as S
from helpers import DAY, ts
from test_filters import good_daily, prior_sessions, today_bars

SAVED = Path(__file__).resolve().parent / "fixtures" / "exa"
KEY = "test-key-not-real"
NAME = "Example Robotics, Inc."
GOOD = ("why: Example Robotics raised its full-year outlook after quarterly results · "
        "src: https://news.example.com/2026/10/20/example-robotics-raises-outlook")


def saved(name):
    return json.loads((SAVED / f"{name}.json").read_text())


class Reply:
    def __init__(self, body=None, status=200):
        self.status_code, self.body = status, body

    def json(self):
        if self.body is None:
            raise ValueError("not JSON")
        return self.body


class FakeExa:
    """Stands in for requests.post. `answer` / `search`: a Reply, or an exception to raise."""

    def __init__(self, answer, search=None):
        self.replies, self.calls = {"/answer": answer, "/search": search}, []

    def __call__(self, url, **kw):
        path = url[len(catalyst.API):]
        self.calls.append((path, kw))
        r = self.replies[path]
        if isinstance(r, Exception):
            raise r
        return r

    @property
    def paths(self):
        return [p for p, _ in self.calls]


class CatalystCase(unittest.TestCase):
    key = KEY

    def setUp(self):
        for p in (mock.patch.dict("os.environ", {"EXA_API_KEY": self.key}),
                  mock.patch.object(C, "load_env", lambda: None),
                  mock.patch.object(catalyst, "company_names", lambda: {"XYZ": NAME})):
            p.start()
            self.addCleanup(p.stop)
        self.logged = []

    def lines(self, exa, syms=("XYZ",)):
        with mock.patch.object(requests, "post", exa):
            return catalyst.lines_for(list(syms), self.logged.append, DAY)


class TestLine(CatalystCase):
    def test_normal_answer(self):
        exa = FakeExa(Reply(saved("answer")))
        self.assertEqual(self.lines(exa), {"XYZ": GOOD})
        self.assertEqual(exa.paths, ["/answer"])                  # one paid call is enough
        self.assertEqual(self.logged, [])
        kw = exa.calls[0][1]
        self.assertEqual(kw["headers"], {"x-api-key": KEY})
        self.assertFalse(kw["allow_redirects"])                   # the key never follows a redirect
        self.assertLessEqual(kw["timeout"], C.CATALYST_TIMEOUT_SECONDS)
        self.assertIn("Example Robotics, Inc. (XYZ)", kw["json"]["query"])

    def test_answer_as_json_text(self):
        body = saved("answer")
        body["answer"] = json.dumps(body["answer"])
        self.assertEqual(self.lines(FakeExa(Reply(body))), {"XYZ": GOOD})

    def test_no_event_says_so(self):
        exa = FakeExa(Reply(saved("answer_none")))
        self.assertEqual(self.lines(exa), {"XYZ": "why: no stock-specific news found"})
        self.assertEqual(exa.paths, ["/answer"])

    def test_price_move_is_not_a_reason(self):
        body = saved("answer")
        body["answer"].update(is_event=False, reason="Shares crossed above the 50-day average")
        self.assertEqual(self.lines(FakeExa(Reply(body))), {"XYZ": catalyst.NOT_FOUND})

    def test_stale_sources_only(self):
        answer, search = saved("answer"), saved("search")
        for page in answer["citations"] + search["results"]:
            page["publishedDate"] = "2026-10-17T15:00:00.000Z"    # 4 days before DAY
        exa = FakeExa(Reply(answer), Reply(search))
        self.assertEqual(self.lines(exa), {"XYZ": catalyst.NOT_FOUND})
        self.assertEqual(exa.paths, ["/answer", "/search"])

    def test_no_results(self):
        answer, search = saved("answer"), saved("search")
        answer["citations"], search["results"] = [], []
        self.assertEqual(self.lines(FakeExa(Reply(answer), Reply(search))), {"XYZ": catalyst.NOT_FOUND})

    def test_uncited_source_falls_back_to_a_headline(self):
        answer = saved("answer")
        answer["answer"]["source_url"] = "https://news.example.com/not-cited"
        exa = FakeExa(Reply(answer), Reply(saved("search")))
        # the quote page and the other company's headline come first and are both passed over
        self.assertEqual(self.lines(exa), {"XYZ": "why: Example Robotics wins a warehouse contract · "
                                                  "src: https://news.example.com/2026/10/20/example-robotics-contract"})
        body = exa.calls[1][1]["json"]
        self.assertEqual(body["startPublishedDate"], "2026-10-18T00:00:00.000Z")
        self.assertEqual(body["numResults"], C.CATALYST_RESULTS)

    def test_undated_source_is_not_used(self):
        answer = saved("answer")
        del answer["citations"][1]["publishedDate"]
        search = saved("search")
        search["results"] = []
        self.assertEqual(self.lines(FakeExa(Reply(answer), Reply(search))), {"XYZ": catalyst.NOT_FOUND})

    def test_long_reason_is_trimmed_cleanly(self):
        body = saved("answer")
        body["answer"]["reason"] = ("Example Robotics won a five-year contract to supply robots\nto twelve large "
                                    "warehouses in the northern region of the country")
        line = self.lines(FakeExa(Reply(body)))["XYZ"]
        reason = line[len("why: "):line.index(" · src: ")]
        self.assertEqual(reason, "Example Robotics won a five-year contract to supply robots to twelve large "
                                 "warehouses…")                   # word 15 is "the": a cut never ends on it
        self.assertLessEqual(len(reason.split()), 15)
        self.assertNotIn("\n", line)


class TestFailures(CatalystCase):
    def assert_left_out(self, exa, why):
        self.assertEqual(self.lines(exa), {})
        self.assertEqual(self.logged, [f"catalyst line left out: XYZ ({why})"])

    def test_timeout(self):
        self.assert_left_out(FakeExa(requests.Timeout(f"key {KEY}")), "timeout")

    def test_connection_error_never_logs_its_text(self):
        self.assert_left_out(FakeExa(requests.ConnectionError(f"key {KEY}")), "ConnectionError")

    def test_http_401(self):
        self.assert_left_out(FakeExa(Reply({"error": "Invalid API key"}, 401)), "HTTP 401")

    def test_http_429(self):
        self.assert_left_out(FakeExa(Reply({"error": "Too many requests"}, 429)), "HTTP 429")

    def test_malformed_json(self):
        self.assert_left_out(FakeExa(Reply(None)), "bad JSON")

    def test_json_of_the_wrong_shape(self):
        for body in ([], {}, {"answer": "plain text", "citations": []}, {"answer": {"is_event": True}}):
            with self.subTest(body=body):
                self.logged = []
                self.assert_left_out(FakeExa(Reply(body)), "unexpected response")

    def test_fallback_search_fails(self):
        answer = saved("answer")
        answer["citations"] = []
        self.assert_left_out(FakeExa(Reply(answer), Reply({}, 500)), "HTTP 500")

    def test_a_slow_batch_waits_for_one_timeout_only(self):
        def slow(url, **kw):                                      # ignores its own timeout, like a trickling reply
            time.sleep(1.5)
            return Reply(saved("answer"))
        with mock.patch.object(C, "CATALYST_TIMEOUT_SECONDS", 0.2):
            t0 = time.monotonic()
            self.assertEqual(self.lines(slow, ("XYZ", "BBB", "CCC")), {})
            self.assertLess(time.monotonic() - t0, 1.0)
        self.assertEqual(self.logged, ["catalyst line left out: XYZ (timeout), BBB (timeout), CCC (timeout)"])

    def test_one_failure_does_not_touch_the_other_symbols(self):
        def post(url, **kw):
            return Reply({}, 500) if "BBB" in kw["json"]["query"] else Reply(saved("answer"))
        self.assertEqual(self.lines(post, ("XYZ", "BBB")), {"XYZ": GOOD})
        self.assertEqual(self.logged, ["catalyst line left out: BBB (HTTP 500)"])


class TestOff(CatalystCase):
    def assert_silent(self):
        exa = FakeExa(Reply(saved("answer")))
        self.assertEqual(self.lines(exa), {})
        self.assertEqual((exa.calls, self.logged), ([], []))

    def test_no_key(self):
        with mock.patch.dict("os.environ"):
            del catalyst.os.environ["EXA_API_KEY"]
            self.assert_silent()

    def test_example_value_is_not_a_key(self):
        with mock.patch.dict("os.environ", {"EXA_API_KEY": "your-exa-api-key"}):
            self.assert_silent()
        self.assertIn("EXA_API_KEY=your-exa-api-key\n", (C.HERE / ".env.example").read_text())

    def test_switched_off(self):
        with mock.patch.object(C, "CATALYST_ENABLED", False):
            self.assert_silent()


class TestHelpers(unittest.TestCase):
    def test_a_cut_never_strands_a_number(self):
        text = "Example Robotics board approved a stock award for its chief executive worth up to $17.3 billion"
        self.assertEqual(text.split()[14], "$17.3")
        self.assertEqual(catalyst.shorten(text), "Example Robotics board approved a stock award for its chief executive…")
        self.assertEqual(catalyst.shorten("Example Robotics wins $17.3 billion deal."),
                         "Example Robotics wins $17.3 billion deal")

    def test_window_edges(self):
        for value, fresh in (("2026-10-18T12:00:00.000Z", True), ("2026-10-18T00:00:00.000Z", True),
                             ("2026-10-18T02:00:00.000Z", False),    # still the 17th in New York
                             ("2026-10-17", False), ("2026-10-22T00:00:00.000Z", True), ("2026-10-23", False),
                             (None, False), ("yesterday", False)):
            with self.subTest(value=value):
                self.assertEqual(catalyst.is_fresh(value, DAY), fresh)

    def test_clean_name(self):
        for raw, want in (("Example Corp. - Class A Common Stock", "Example Corp."),
                          ("Example Motor Company Common Stock", "Example Motor Company"),
                          ("Example Inc. Class B", "Example Inc."), ("", "")):
            self.assertEqual(catalyst.clean_name(raw), want)

    def test_headline_must_name_the_company(self):
        n = catalyst.names_company
        self.assertTrue(n("XYZ wins contract", "XYZ", ""))
        self.assertFalse(n("Xyz wins contract", "XYZ", ""))
        self.assertFalse(n("Consumers see all prices rise", "ALL", "Allied Example Corp"))
        self.assertFalse(n("American shoppers spend more", "AEX", "American Example Inc."))
        self.assertTrue(n("American Example raises outlook", "AEX", "American Example Inc."))

    def test_headline_drops_the_site_name_only(self):
        self.assertEqual(catalyst.headline("Example Robotics wins a contract - Example News"),
                         "Example Robotics wins a contract")
        self.assertEqual(catalyst.headline("Example - raises outlook"), "Example - raises outlook")


class TestAlertEndToEnd(CatalystCase):
    """scanner_b.run_live from bars to the message that is sent."""

    def run_scan(self, exa):
        good, sent, state = pd.concat([prior_sessions(), today_bars()]), [], {}
        with mock.patch.object(scanner_a, "load", lambda d: {"gappers": [{"schwab_symbol": "XYZ"}]}), \
                mock.patch.object(S, "daily_cached", lambda s, d: good_daily()), \
                mock.patch.object(S, "intraday", lambda s, a, b: good), \
                mock.patch.object(econ_calendar, "all_events", lambda: ([], "x")), \
                mock.patch.object(econ_calendar, "covered_weeks", lambda: set()), \
                mock.patch.object(catalyst, "now_et", lambda: ts(DAY, "10:05").to_pydatetime()), \
                mock.patch.object(notify, "send", lambda text, title="": sent.append(text) or True), \
                mock.patch.object(requests, "post", exa):
            scanner_b.run_live(ts(DAY, "10:05").to_pydatetime(), state, self.logged.append)
        self.assertEqual(state["alerted"], ["XYZ"])
        self.assertEqual(len(sent), 1)
        return sent[0], state["alerts"][0]

    def test_line_sits_under_the_news_tag_and_above_the_footer(self):
        text, alert = self.run_scan(FakeExa(Reply(saved("answer"))))
        lines = text.split("\n")
        self.assertTrue(lines[0].startswith("🟢 <b>XYZ</b>"))
        self.assertTrue(lines[-3].startswith("📰 "))
        self.assertEqual(lines[-2], GOOD)
        self.assertTrue(lines[-1].startswith("<i>Gap and go alert #1"))
        self.assertEqual(alert["catalyst"], GOOD)                 # kept with the alert, to check later

    def test_link_is_escaped_for_telegram(self):
        body = copy.deepcopy(saved("answer"))
        url = "https://news.example.com/a?x=1&y=2"
        body["answer"].update(source_url=url, reason="Example <b> deal")
        body["citations"][1]["url"] = url
        text, _ = self.run_scan(FakeExa(Reply(body)))
        self.assertIn("why: Example &lt;b&gt; deal · src: https://news.example.com/a?x=1&amp;y=2", text)

    def test_exa_failure_does_not_stop_or_change_the_alert(self):
        with mock.patch.object(C, "CATALYST_ENABLED", False):
            plain, _ = self.run_scan(FakeExa(Reply(saved("answer"))))
        for broken in (requests.Timeout(), requests.ConnectionError(), RuntimeError("boom"), Reply({}, 401),
                       Reply({}, 429), Reply(None)):
            with self.subTest(broken=repr(broken)):
                self.logged = []
                text, alert = self.run_scan(FakeExa(broken))
                self.assertEqual(text, plain)
                self.assertNotIn("catalyst", alert)
                self.assertEqual(len(self.logged), 1)

    def test_a_bug_in_the_lookup_does_not_stop_the_alert(self):
        with mock.patch.object(catalyst, "company_names", side_effect=RuntimeError("boom")):
            text, _ = self.run_scan(FakeExa(Reply(saved("answer"))))
        self.assertNotIn("why:", text)
        self.assertEqual(self.logged, ["catalyst line left out: RuntimeError"])


class TestCommandLine(CatalystCase):
    def run_cli(self, exa, *argv):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(requests, "post", exa), \
                mock.patch.object(catalyst, "now_et", lambda: ts(DAY, "10:05").to_pydatetime()), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = catalyst.main(list(argv))
        return rc, out.getvalue(), err.getvalue()

    def test_prints_the_line_and_the_cost_of_both_calls(self):
        self.assertEqual(self.run_cli(FakeExa(Reply(saved("answer"))), "xyz"), (0, GOOD + "\ncost: $0.0050\n", ""))
        answer = saved("answer")
        answer["citations"] = []
        rc, out, _ = self.run_cli(FakeExa(Reply(answer), Reply(saved("search"))), "XYZ")
        self.assertEqual((rc, out.split("\n")[1]), (0, "cost: $0.0120"))

    def test_failure_and_missing_key(self):
        self.assertEqual(self.run_cli(FakeExa(Reply({}, 401)), "XYZ"), (1, "", "Exa lookup failed: HTTP 401\n"))
        with mock.patch.dict("os.environ", {"EXA_API_KEY": ""}):
            self.assertEqual(self.run_cli(FakeExa(None), "XYZ")[0], 2)


if __name__ == "__main__":
    unittest.main()
