"""Hand-built bars for the tests. No network."""
import datetime as dt
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from market_calendar import ET  # noqa: E402

DAY = dt.date(2026, 10, 21)          # a Wednesday, a trading day


def ts(day, hhmm):
    h, m = map(int, hhmm.split(":"))
    return pd.Timestamp(dt.datetime(day.year, day.month, day.day, h, m), tz=ET)


def bars(day, rows):
    """rows: list of (HH:MM, open, high, low, close, volume) -> 5-min bar frame (index = bar start)."""
    idx = [ts(day, r[0]) for r in rows]
    return pd.DataFrame([r[1:] for r in rows], index=pd.DatetimeIndex(idx),
                        columns=["open", "high", "low", "close", "volume"]).astype(float)


def flat_session(day, start="09:30", end="16:00", price=10.0, vol=1000, step_min=5):
    """Flat regular-hours bars at `price` with constant volume."""
    out, t = [], dt.datetime.combine(day, dt.time(*map(int, start.split(":"))))
    stop = dt.datetime.combine(day, dt.time(*map(int, end.split(":"))))
    while t < stop:
        out.append((t.strftime("%H:%M"), price, price, price, price, vol))
        t += dt.timedelta(minutes=step_min)
    return bars(day, out)


def daily(n, close=100.0, last_high=None, last_close=None, today=None, today_open=None, end=DAY):
    """n prior sessions of flat daily bars ending the session before `end` (weekdays only)."""
    dates, d = [], end - dt.timedelta(days=1)
    while len(dates) < n:
        if d.weekday() < 5:
            dates.append(d)
        d -= dt.timedelta(days=1)
    dates.reverse()
    df = pd.DataFrame({"open": close, "high": close, "low": close, "close": close, "volume": 1e6},
                      index=pd.DatetimeIndex([pd.Timestamp(x) for x in dates]))
    if last_high is not None:
        df.iloc[-1, df.columns.get_loc("high")] = last_high
    if last_close is not None:
        df.iloc[-1, df.columns.get_loc("close")] = last_close
    if today_open is not None:
        df.loc[pd.Timestamp(end)] = [today_open, today_open, today_open, today_open, 1e6]
    return df.astype(float)
