"""Writes the synthetic daily bars in this folder. No real market data; every name is made up.

  python3 tests/fixtures/make_fixtures.py

Each file has the shape of a daily cache file (data/cache/daily/<SYM>.csv) for one kind of stock:
  THN_B, THQ_B  class shares that trade on about 1 session in 7, a few hundred shares at a time
  LIQ_B         a liquid class share: a bar every session, millions of shares a day
  MODR          a quieter stock: a bar on most sessions, a median of about 74,000 shares a day
"""
import datetime as dt
import sys
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
from market_calendar import trading_days_between  # noqa: E402

START, END = dt.date(2025, 9, 2), dt.date(2026, 10, 26)


def frame(days, seed, price, volume, one_print):
    """A seeded random walk. one_print = the stock printed once that day, so open = high = low = close."""
    rng = np.random.default_rng(seed)
    n = len(days)
    close = price * np.cumprod(1 + rng.normal(0, 0.012, n))
    open_ = close * (1 + rng.normal(0, 0.005, n))
    high, low = np.maximum(open_, close) * 1.004, np.minimum(open_, close) * 0.996
    if one_print:
        open_ = high = low = close
    vol = np.round(volume * np.exp(rng.normal(0, 0.5, n)))
    return pd.DataFrame({"open": open_, "high": high, "low": low, "close": close, "volume": vol},
                        index=pd.DatetimeIndex([pd.Timestamp(d) for d in days])).round(2)


def main():
    days = trading_days_between(START, END)
    keep = lambda seed, share: [d for d, x in zip(days, np.random.default_rng(seed).random(len(days))) if x < share]  # noqa: E731
    frame(keep(1, 0.15), 11, 400.0, 200, True).to_csv(HERE / "daily_THN_B.csv")
    frame(keep(2, 0.12), 12, 300.0, 200, True).to_csv(HERE / "daily_THQ_B.csv")
    frame(days, 13, 500.0, 4_000_000, False).to_csv(HERE / "daily_LIQ_B.csv")
    frame(keep(4, 0.87), 14, 11.0, 74_000, False).to_csv(HERE / "daily_MODR.csv")


if __name__ == "__main__":
    main()
