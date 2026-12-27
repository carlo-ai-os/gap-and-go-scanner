"""NYSE trading days for 2020-2027, evaluated in America/New_York.

Source: https://www.nyse.com/markets/hours-calendars (holidays and the 1:00 pm early closes).
Past years were also checked against the weekdays missing from SPY's daily bars, which adds the
2025-01-09 national day of mourning. Past years are needed for replays and for baselines that
reach back. A year outside the list fails closed: is_trading_day raises CalendarMissing, and
run.py sends a FAILED alert. Add each new year when NYSE publishes it.
"""
from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")

HOLIDAYS = {
    # 2020
    dt.date(2020, 1, 1), dt.date(2020, 1, 20), dt.date(2020, 2, 17), dt.date(2020, 4, 10),
    dt.date(2020, 5, 25), dt.date(2020, 7, 3), dt.date(2020, 9, 7), dt.date(2020, 11, 26),
    dt.date(2020, 12, 25),
    # 2021
    dt.date(2021, 1, 1), dt.date(2021, 1, 18), dt.date(2021, 2, 15), dt.date(2021, 4, 2),
    dt.date(2021, 5, 31), dt.date(2021, 7, 5), dt.date(2021, 9, 6), dt.date(2021, 11, 25),
    dt.date(2021, 12, 24),
    # 2022
    dt.date(2022, 1, 17), dt.date(2022, 2, 21), dt.date(2022, 4, 15), dt.date(2022, 5, 30),
    dt.date(2022, 6, 20), dt.date(2022, 7, 4), dt.date(2022, 9, 5), dt.date(2022, 11, 24),
    dt.date(2022, 12, 26),
    # 2023
    dt.date(2023, 1, 2), dt.date(2023, 1, 16), dt.date(2023, 2, 20), dt.date(2023, 4, 7),
    dt.date(2023, 5, 29), dt.date(2023, 6, 19), dt.date(2023, 7, 4), dt.date(2023, 9, 4),
    dt.date(2023, 11, 23), dt.date(2023, 12, 25),
    # 2024
    dt.date(2024, 1, 1), dt.date(2024, 1, 15), dt.date(2024, 2, 19), dt.date(2024, 3, 29),
    dt.date(2024, 5, 27), dt.date(2024, 6, 19), dt.date(2024, 7, 4), dt.date(2024, 9, 2),
    dt.date(2024, 11, 28), dt.date(2024, 12, 25),
    # 2025
    dt.date(2025, 1, 1), dt.date(2025, 1, 9), dt.date(2025, 1, 20), dt.date(2025, 2, 17), dt.date(2025, 4, 18),
    dt.date(2025, 5, 26), dt.date(2025, 6, 19), dt.date(2025, 7, 4), dt.date(2025, 9, 1),
    dt.date(2025, 11, 27), dt.date(2025, 12, 25),
    # 2026
    dt.date(2026, 1, 1), dt.date(2026, 1, 19), dt.date(2026, 2, 16), dt.date(2026, 4, 3),
    dt.date(2026, 5, 25), dt.date(2026, 6, 19), dt.date(2026, 7, 3), dt.date(2026, 9, 7),
    dt.date(2026, 11, 26), dt.date(2026, 12, 25),
    # 2027
    dt.date(2027, 1, 1), dt.date(2027, 1, 18), dt.date(2027, 2, 15), dt.date(2027, 3, 26),
    dt.date(2027, 5, 31), dt.date(2027, 6, 18), dt.date(2027, 7, 5), dt.date(2027, 9, 6),
    dt.date(2027, 11, 25), dt.date(2027, 12, 24),
}
EARLY_CLOSES = {  # 13:00 ET close
    dt.date(2020, 11, 27), dt.date(2020, 12, 24),
    dt.date(2021, 11, 26),
    dt.date(2022, 11, 25),
    dt.date(2023, 7, 3), dt.date(2023, 11, 24),
    dt.date(2024, 7, 3), dt.date(2024, 11, 29), dt.date(2024, 12, 24),
    dt.date(2025, 7, 3), dt.date(2025, 11, 28), dt.date(2025, 12, 24),
    dt.date(2026, 11, 27), dt.date(2026, 12, 24),
    dt.date(2027, 11, 26),
}
COVERED_YEARS = {2020, 2021, 2022, 2023, 2024, 2025, 2026, 2027}
REGULAR_OPEN = dt.time(9, 30)
REGULAR_CLOSE = dt.time(16, 0)
EARLY_CLOSE = dt.time(13, 0)


class CalendarMissing(RuntimeError):
    pass


def now_et() -> dt.datetime:
    return dt.datetime.now(ET)


def is_trading_day(d: dt.date) -> bool:
    if d.year not in COVERED_YEARS:
        raise CalendarMissing(f"NYSE holiday list has no {d.year}; add it to market_calendar.py")
    return d.weekday() < 5 and d not in HOLIDAYS


def session_close(d: dt.date) -> dt.time:
    return EARLY_CLOSE if d in EARLY_CLOSES else REGULAR_CLOSE


def previous_trading_day(d: dt.date) -> dt.date:
    p = d - dt.timedelta(days=1)
    while not is_trading_day(p):
        p -= dt.timedelta(days=1)
    return p


def is_last_trading_day_of_week(d: dt.date) -> bool:
    """True when no trading day follows d in the same Mon-Fri week."""
    x = d + dt.timedelta(days=1)
    while x.weekday() < 5:
        if is_trading_day(x):
            return False
        x += dt.timedelta(days=1)
    return True


def trading_days_between(a: dt.date, b: dt.date) -> list:
    """Trading days a..b inclusive."""
    out, d = [], a
    while d <= b:
        if is_trading_day(d):
            out.append(d)
        d += dt.timedelta(days=1)
    return out


def hm(s: str) -> dt.time:
    h, m = s.split(":")
    return dt.time(int(h), int(m))


def at(d: dt.date, t) -> dt.datetime:
    """ET-aware datetime for date d at time t (dt.time or 'HH:MM')."""
    if isinstance(t, str):
        t = hm(t)
    return dt.datetime.combine(d, t, tzinfo=ET)


def shift(t: dt.time, minutes: int) -> dt.time:
    x = dt.datetime.combine(dt.date(2000, 1, 3), t) + dt.timedelta(minutes=minutes)
    return x.time()
