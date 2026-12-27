"""Market data. To use another broker or data vendor, replace this file and schwab_client.py.

Read-only calls only: quotes, price history, instruments. No order code.

Never pass need_extended_hours_data=False: Schwab then returns 0 candles. History is pulled
with extended hours and filtered to regular hours in gap_and_go.py.
"""
from __future__ import annotations

import datetime as dt
import time
from pathlib import Path

import pandas as pd

import config as C
from market_calendar import ET

_client = None
_last_call = 0.0


class SchwabError(RuntimeError):
    pass


def token_path() -> Path:
    """Absolute path of the Schwab token file (SCHWAB_TOKEN_PATH)."""
    from schwab_client import settings
    return settings()["token_path"]


def client():
    global _client
    if _client is None:
        from schwab_client import get_client
        _client = get_client()
    return _client


def _throttle():
    global _last_call
    wait = C.SCHWAB_MIN_SECONDS_BETWEEN_CALLS - (time.monotonic() - _last_call)
    if wait > 0:
        time.sleep(wait)
    _last_call = time.monotonic()


def _transient_types():
    import http.client
    types = [OSError, http.client.HTTPException]
    try:
        import httpx
        types.append(httpx.TransportError)
    except ImportError:
        pass
    return tuple(types)


_sleep = time.sleep          # tests replace this


def _call(fn, *a, **kw):
    """One Schwab call with retries (backtest/RULES.md §8): HTTP 429 and 5xx, OSError,
    http.client.HTTPException and httpx transport errors are retried after 2 / 4 / 8 s; any
    other non-200 raises at once. Error text carries the status or class name only."""
    name = getattr(fn, "__name__", "schwab")
    last = ""
    for attempt in range(len(C.SCHWAB_RETRY_BACKOFF) + 1):
        if attempt:
            _sleep(C.SCHWAB_RETRY_BACKOFF[attempt - 1])
        _throttle()
        try:
            r = fn(*a, **kw)
        except _transient_types() as e:
            last = type(e).__name__
            continue
        if r.status_code == 429 or r.status_code >= 500:
            last = f"HTTP {r.status_code}"
            continue
        if r.status_code != 200:
            raise SchwabError(f"HTTP {r.status_code} from {name}")
        return r.json()
    raise SchwabError(f"{last} from {name} after {len(C.SCHWAB_RETRY_BACKOFF) + 1} tries")


# ----------------------------------------------------------------- symbols

def to_schwab(sym: str) -> str:
    """NASDAQ Trader 'BRK.B' -> Schwab 'BRK/B'."""
    return sym.replace(".", "/")


# ----------------------------------------------------------------- quotes

def quotes(symbols: list) -> dict:
    """{symbol: {last, prev_close, quote_time (ET), security_status}} in batches of QUOTE_BATCH."""
    c, out = client(), {}
    for i in range(0, len(symbols), C.QUOTE_BATCH):
        batch = symbols[i:i + C.QUOTE_BATCH]
        j = _call(c.get_quotes, batch)
        for sym, q in j.items():
            if sym == "errors" or not isinstance(q, dict) or "quote" not in q:
                continue
            qq, ext = q["quote"], q.get("extended") or {}
            last = qq.get("lastPrice")
            qt = max(qq.get("quoteTime") or 0, qq.get("tradeTime") or 0, ext.get("quoteTime") or 0)
            # premarket: the extended-session last when it is the newer print
            if ext.get("lastPrice") and (ext.get("tradeTime") or 0) > (qq.get("tradeTime") or 0):
                last, qt = ext["lastPrice"], ext.get("tradeTime") or qt
            reg = q.get("regular") or {}
            tt = max(qq.get("tradeTime") or 0, ext.get("tradeTime") or 0)
            # prev_close = quote closePrice: NOT used for the gap. Schwab rolls it late for many
            # symbols, hours after the session. regular_last =
            # regular.regularMarketLastPrice = the last regular-session print (yesterday's close
            # before the open), the fallback when the daily bar is missing.
            out[sym] = {"last": last, "prev_close": qq.get("closePrice"),
                        "regular_last": reg.get("regularMarketLastPrice"),
                        "quote_time": dt.datetime.fromtimestamp(qt / 1000, ET) if qt else None,
                        "trade_time": dt.datetime.fromtimestamp(tt / 1000, ET) if tt else None,
                        "security_status": qq.get("securityStatus")}
    return out


# ----------------------------------------------------------------- history

def _frame(candles: list) -> pd.DataFrame:
    if not candles:
        return pd.DataFrame(columns=["open", "high", "low", "close", "volume"],
                            index=pd.DatetimeIndex([], tz=ET))
    df = pd.DataFrame(candles)
    df.index = pd.to_datetime(df["datetime"], unit="ms", utc=True).dt.tz_convert(ET)
    df = df[["open", "high", "low", "close", "volume"]].astype(float)
    return df[~df.index.duplicated(keep="last")].sort_index()


def intraday(symbol: str, start: dt.datetime, end: dt.datetime, minutes: int = 5) -> pd.DataFrame:
    """Extended-hours bars, index = bar start in ET. 5-min reaches back ~6.5 months, 1-min ~45 days,
    30-min ~8.5 months."""
    c = client()
    fn = {1: c.get_price_history_every_minute, 5: c.get_price_history_every_five_minutes,
          30: c.get_price_history_every_thirty_minutes}[minutes]
    j = _call(fn, symbol, start_datetime=start, end_datetime=end)
    return _frame(j.get("candles", []))


def daily(symbol: str, start: dt.datetime, end: dt.datetime) -> pd.DataFrame:
    """Daily bars, index = naive session date. Schwab can return two candles for the latest
    session (stamped 00:00 and 01:00 ET); keep one per date, the one with the larger volume."""
    j = _call(client().get_price_history_every_day, symbol, start_datetime=start, end_datetime=end)
    cs = j.get("candles", [])
    if not cs:
        return pd.DataFrame(columns=["open", "high", "low", "close", "volume"])
    df = pd.DataFrame(cs)
    df["date"] = pd.to_datetime(df["datetime"], unit="ms", utc=True).dt.tz_convert(ET).dt.tz_localize(None).dt.normalize()
    df = df.sort_values(["date", "volume"]).drop_duplicates("date", keep="last").set_index("date")
    df.index.name = None
    return df[["open", "high", "low", "close", "volume"]].astype(float)


def daily_cached(symbol: str, today: dt.date) -> pd.DataFrame:
    """Daily bars cached in data/cache/daily/<SYM>.csv, refreshed at most once per ET date.
    A row for `today` may be missing or in progress; gap_and_go only reads rows before the day
    (D1, D2) and uses the daily open only as D3's last resort."""
    d = C.CACHE / "daily"
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{symbol.replace('/', '_')}.csv"
    stamp = p.with_suffix(".fetched")
    if p.exists() and stamp.exists() and stamp.read_text().strip() == today.isoformat():
        df = pd.read_csv(p, index_col=0, parse_dates=True)
        return df
    end = dt.datetime.now()
    df = daily(symbol, end - dt.timedelta(days=C.DAILY_HISTORY_CALENDAR_DAYS), end)
    tmp = p.with_suffix(".tmp")
    df.to_csv(tmp)
    tmp.replace(p)                                   # atomic: a side run never tears a live read
    stamp.write_text(today.isoformat())
    return df


# ----------------------------------------------------------------- instruments (market cap)

def market_caps(symbols: list, stats: dict = None) -> dict:
    """{schwab_symbol: (market_cap or None, asset_type)} via get_instruments FUNDAMENTAL.
    The field read is instruments[].fundamental.marketCap (USD).
    `stats` (optional) gets {"batches": n, "short": [(first symbol, returned, requested)]}
    for batches that came back with fewer than UNIVERSE_MIN_BATCH_RETURN of their symbols."""
    c, out = client(), {}
    proj = c.Instrument.Projection.FUNDAMENTAL
    short, n = [], 0
    for i in range(0, len(symbols), C.INSTRUMENT_BATCH):
        batch = symbols[i:i + C.INSTRUMENT_BATCH]
        j = _call(c.get_instruments, batch, proj)
        got = j.get("instruments", [])
        n += 1
        if len(got) < C.UNIVERSE_MIN_BATCH_RETURN * len(batch):
            short.append((batch[0], len(got), len(batch)))
        for ins in got:
            f = ins.get("fundamental") or {}
            out[ins.get("symbol")] = (f.get("marketCap"), ins.get("assetType"))
    if stats is not None:
        stats.update(batches=n, short=short)
    return out
