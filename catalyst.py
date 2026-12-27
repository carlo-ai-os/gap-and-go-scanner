"""The catalyst line: why a stock is moving, with a source link, from the Exa search API.

    why: raised its full-year outlook after quarterly results · src: https://example.com/article
    why: no stock-specific news found

Exa's answer endpoint writes the reason and names the page it came from. The reason is used only
when that page is one of the answer's own citations and was published inside the window. When the
answer names an event but its page fails that check, a search limited to the same window supplies a
headline that names the company and an event. When the answer finds no event, the line says so.

A tag, never a filter: a failure here only means that an alert goes out without the line.
Off unless EXA_API_KEY is set (environment or .env) and config.CATALYST_ENABLED is True.
The key is never printed or logged: errors are reported by class and HTTP status only.

    python catalyst.py NVDA                 # print the line and what Exa charged for it
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import threading
import time

import config as C
from market_calendar import ET, now_et

API = "https://api.exa.ai"
PLACEHOLDER_KEY = "your-exa-api-key"        # the value in .env.example: not a key
NOT_FOUND = "why: no stock-specific news found"
MAX_URL = 600                               # a longer link is treated as unusable

SCHEMA = {
    "type": "object",
    "properties": {
        "reason": {"type": "string", "description": "The news event, or an empty string if there is none"},
        "source_url": {"type": "string", "description": "URL of the page that reports the event"},
        "is_event": {"type": "boolean", "description": "True only when the reason is something that happened to the "
                     "company. False for a price move, a chart level, a valuation opinion or a general article"},
    },
    "required": ["reason", "source_url", "is_event"],
}
# Security names in the stock list end in the share type ("Example Corp. - Class A Common Stock").
SHARE_TYPE = re.compile(r"\s+(?:-\s+.*|(?:class [a-z]\b.*|common (?:stock|shares?|units?)|ordinary shares?|"
                        r"american depositary).*)$", re.I)
LEGAL_WORDS = {"the", "inc", "incorporated", "corp", "corporation", "co", "company", "companies", "ltd", "limited",
               "plc", "llc", "lp", "sa", "nv", "ag", "se", "group", "holding", "holdings", "trust", "and", "of", "&"}
# First words shared by many companies: a headline must carry the next word of the name too.
COMMON_FIRST_WORDS = {"advanced", "american", "applied", "first", "general", "global", "international", "national",
                      "new", "united", "us"}
# A fallback headline must name an event. Without this, pages such as "XYZ jumps 3%" or a quote page pass as a reason.
EVENT_WORDS = re.compile(
    r"\b(?:earnings|results|revenues?|profits?|guidance|outlook|forecasts?|sales|acqui\w+|merge\w*|buyout|takeover|"
    r"deal|"
    r"contracts?|orders?|awarded|partner\w*|agreement|fda|approv\w+|clearance|trial|patents?|lawsuit|sues|settle\w*|"
    r"probe|investigation|upgrade[sd]?|downgrade[sd]?|price target|initiat\w+|offering|buyback|repurchase|"
    r"stock split|ceo|cfo|appoint\w*|resign\w*|launch\w*|unveil\w*|recall\w*|stake|spin-?off|bankruptcy|"
    r"layoffs)\b", re.I)
DANGLING = {"a", "an", "the", "and", "or", "but", "of", "to", "in", "on", "at", "by", "for", "from", "with", "after",
            "as", "its", "their", "into", "amid", "than", "that", "which", "up", "worth", "about", "nearly", "over"}


class CatalystError(Exception):
    """Exa gave no usable response. The message never holds the key or the request."""


def api_key():
    """The Exa key, or None when it is not set or is still the example value."""
    try:
        C.load_env()
    except Exception:
        pass
    key = (os.environ.get("EXA_API_KEY") or "").strip()
    return None if key in ("", PLACEHOLDER_KEY) else key


def enabled() -> bool:
    return bool(C.CATALYST_ENABLED and api_key())


# ----------------------------------------------------------------- pure helpers
def clean_name(security_name: str) -> str:
    """'Example Corp. - Class A Common Stock' -> 'Example Corp.'"""
    return SHARE_TYPE.sub("", (security_name or "").strip()).strip(" ,")


def shorten(text: str, max_words: int = None) -> str:
    """One line of at most `max_words` words. A cut ends on a full word that can close a phrase, then '…'.
    It never ends on a number, because the unit after it is gone ("$17.3" of "$17.3 billion")."""
    limit = C.CATALYST_MAX_WORDS if max_words is None else max_words
    words = (text or "").split()
    if len(words) <= limit:
        return " ".join(words).rstrip(" .")
    words = words[:limit]
    while len(words) > 1 and (words[-1].lower().strip(",;:-") in DANGLING or re.search(r"\d", words[-1])):
        words.pop()
    return " ".join(words).rstrip(" .,;:-") + "…"


def published_day(value):
    """New York date of an Exa publishedDate; None when missing or unreadable.
    Midnight means that the page gave a day without a time, so that day is kept as it stands."""
    try:
        t = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if t.tzinfo is None or (t.hour, t.minute, t.second) == (0, 0, 0):
        return t.date()
    return t.astimezone(ET).date()


def is_fresh(value, today: dt.date) -> bool:
    """Published in the last CATALYST_WINDOW_DAYS calendar days. No date = not fresh.
    One day ahead is allowed: a page dated in Asia can already be on tomorrow."""
    d = published_day(value)
    return d is not None and today - dt.timedelta(days=C.CATALYST_WINDOW_DAYS) <= d <= today + dt.timedelta(days=1)


def usable_url(url) -> bool:
    return isinstance(url, str) and len(url) <= MAX_URL and re.fullmatch(r"https?://\S+", url) is not None


def names_company(title: str, sym: str, name: str) -> bool:
    """True when a headline carries the ticker in capitals or the first distinctive word of the company name
    (the first two when the first is a common one, such as "American")."""
    if re.search(rf"(?<![A-Za-z0-9]){re.escape(sym)}(?![A-Za-z0-9])", title) and len(sym) > 1:
        return True
    words = [w for w in re.findall(r"[a-z0-9&]+", name.lower()) if w not in LEGAL_WORDS]
    start = " ".join(words[:2] if words and words[0] in COMMON_FIRST_WORDS else words[:1])
    return bool(start) and re.search(rf"\b{re.escape(start)}\b", title.lower()) is not None


def headline(title: str) -> str:
    """A page title without the site name at its end. A very short rest means the end was not a site name."""
    full = " ".join(title.split())
    head = re.split(r"\s+[|–—-]\s+(?=[^|–—]{1,40}$)", full)[0]
    return head if len(head.split()) >= 4 else full


def format_line(reason: str, url: str) -> str:
    return f"why: {shorten(reason)} · src: {url}"


# ----------------------------------------------------------------- Exa calls
def _post(path: str, body: dict, key: str, deadline: float) -> dict:
    import requests
    left = deadline - time.monotonic()
    if left <= 0:
        raise CatalystError("timeout")
    try:
        # no redirects: requests would pass the x-api-key header on to the new address
        r = requests.post(API + path, headers={"x-api-key": key}, json=body, timeout=left, allow_redirects=False)
    except requests.Timeout:
        raise CatalystError("timeout") from None
    except requests.RequestException as e:
        raise CatalystError(type(e).__name__) from None
    if r.status_code != 200:
        raise CatalystError(f"HTTP {r.status_code}")
    try:
        data = r.json()
    except ValueError:
        raise CatalystError("bad JSON") from None
    if not isinstance(data, dict):
        raise CatalystError("unexpected response")
    return data


def _pages(data: dict, field: str) -> list:
    pages = data.get(field)
    if not isinstance(pages, list):
        raise CatalystError("unexpected response")
    return [p for p in pages if isinstance(p, dict)]


def _cost(data: dict) -> float:
    try:
        return float(data["costDollars"]["total"])
    except (KeyError, TypeError, ValueError):
        return 0.0


def _who(sym: str, name: str) -> str:
    return f"{name} ({sym})" if name else f"{sym} (US stock ticker)"


def answer_body(sym: str, name: str, today: dt.date) -> dict:
    """/answer has no date filter, so the window goes into the text and is checked again on the citation."""
    who, since = _who(sym, name), today - dt.timedelta(days=C.CATALYST_WINDOW_DAYS)
    return {
        "query": f"What news is moving {who} stock? Company news from {since:%B %d, %Y} to {today:%B %d, %Y}",
        "systemPrompt": (
            f"Report the one news event about {who} itself that matters most for its stock, using only pages "
            f"published on or after {since.isoformat()}. State the event in at most {C.CATALYST_MAX_WORDS} plain "
            "words, for example an earnings result, guidance, a deal, a regulatory decision, a contract or an "
            "analyst rating change. None of these is an event: a price move, a moving average or other chart level, "
            "an article on whether the stock is cheap or expensive, news about the whole market, or news about "
            "another company with a similar name. source_url must be the page that reports the event. "
            "If there is no such event, return empty strings and is_event false. Never guess."),
        "outputSchema": SCHEMA,
    }


def search_body(sym: str, name: str, today: dt.date) -> dict:
    since = today - dt.timedelta(days=C.CATALYST_WINDOW_DAYS)
    return {"query": f"latest company news on {_who(sym, name)}", "type": "auto", "numResults": C.CATALYST_RESULTS,
            "startPublishedDate": f"{since.isoformat()}T00:00:00.000Z"}


def from_answer(data: dict, today: dt.date):
    """The line from an /answer response. NOT_FOUND when Exa reports no event for the stock; None when it
    reports one without a fresh citation, so that look_up tries the search. Pure."""
    a = data.get("answer")
    if isinstance(a, str):                         # the schema can come back as JSON text
        try:
            a = json.loads(a)
        except ValueError:
            a = None
    if not isinstance(a, dict) or not isinstance(a.get("is_event"), bool):
        raise CatalystError("unexpected response")
    pages = _pages(data, "citations")
    reason, url = a.get("reason"), a.get("source_url")
    if not a["is_event"] or not isinstance(reason, str) or not reason.strip():
        return NOT_FOUND
    if not usable_url(url):
        return None
    for p in pages:
        if isinstance(p.get("url"), str) and p["url"].rstrip("/") == url.rstrip("/"):
            return format_line(reason, p["url"]) if is_fresh(p.get("publishedDate"), today) else None
    return None


def from_search(data: dict, sym: str, name: str, today: dt.date):
    """The line from the first fresh /search result whose headline names the company and an event,
    or None. Pure."""
    for p in _pages(data, "results"):
        title = p.get("title")
        if (isinstance(title, str) and names_company(title, sym, name) and EVENT_WORDS.search(title)
                and usable_url(p.get("url")) and is_fresh(p.get("publishedDate"), today)):
            return format_line(headline(title), p["url"])
    return None


def look_up(sym: str, name: str, key: str, today: dt.date, deadline: float) -> tuple:
    """(line, cost in dollars). Raises CatalystError when Exa fails; `deadline` is a time.monotonic() value."""
    data = _post("/answer", answer_body(sym, name, today), key, deadline)
    cost, line = _cost(data), from_answer(data, today)
    if line is None:
        data = _post("/search", search_body(sym, name, today), key, deadline)
        cost, line = cost + _cost(data), from_search(data, sym, name, today)
    return line or NOT_FOUND, cost


# ----------------------------------------------------------------- used by scanner_b
def company_names() -> dict:
    """{schwab_symbol: company name} from the stock list; empty when there is no list."""
    try:
        import universe
        return {r["schwab_symbol"]: clean_name(r["name"]) for r in universe.load()}
    except Exception:
        return {}


def lines_for(syms: list, log, today: dt.date = None) -> dict:
    """{symbol: line} for the symbols Exa answered for. Never raises. All symbols are looked up at the
    same time, so a batch of alerts waits CATALYST_TIMEOUT_SECONDS at most, not that long for each one.
    Failures make one log line; those symbols are left out."""
    try:
        if not syms or not enabled():
            return {}
        deadline = time.monotonic() + C.CATALYST_TIMEOUT_SECONDS
        key, today, names, found, failed = api_key(), today or now_et().date(), company_names(), {}, {}

        def work(sym):
            try:
                found[sym] = look_up(sym, names.get(sym, ""), key, today, deadline)[0]
            except CatalystError as e:
                failed[sym] = str(e)
            except Exception as e:                 # never str(e): it could carry the request
                failed[sym] = type(e).__name__

        # Daemon threads: a request timeout limits each read, not the whole call, so the wait is cut here.
        threads = [threading.Thread(target=work, args=(s,), daemon=True) for s in syms]
        for t in threads:
            t.start()
        for t in threads:
            t.join(max(0.0, deadline - time.monotonic()))
        lines = {s: found[s] for s in syms if s in found}
        missing = [f"{s} ({failed.get(s, 'timeout')})" for s in syms if s not in lines]
        if missing:
            log("catalyst line left out: " + ", ".join(missing))
        return lines
    except Exception as e:
        try:
            log(f"catalyst line left out: {type(e).__name__}")
        except Exception:
            pass
        return {}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Print the catalyst line for one ticker, and what Exa charged.")
    ap.add_argument("ticker")
    ap.add_argument("name", nargs="?", help="company name (default: from the stock list, if there is one)")
    args = ap.parse_args(argv)
    sym = args.ticker.upper()
    key = api_key()
    if not key:
        print("EXA_API_KEY is not set. Add it to .env or to your environment.", file=sys.stderr)
        return 2
    name = args.name or company_names().get(sym, "")
    try:
        line, cost = look_up(sym, name, key, now_et().date(), time.monotonic() + C.CATALYST_TIMEOUT_SECONDS)
    except CatalystError as e:
        print(f"Exa lookup failed: {e}", file=sys.stderr)
        return 1
    print(line)
    print(f"cost: ${cost:.4f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
