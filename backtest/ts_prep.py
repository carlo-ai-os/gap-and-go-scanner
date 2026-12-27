"""Convert TradeStation bar files into bt.py's data layout (RULES.md A7, the real test of A6).

  python3 backtest/ts_prep.py

This repo does not download from TradeStation: export the bars yourself. The folder is
backtest/data/tradestation, or the one named in the TS_STORE environment variable.

Reads  <store>/<SYM>/{1d,5m}/*.csv   columns TimeStamp (UTC bar END), Open, High, Low, Close, TotalVolume
Writes <store>/bt_data/
         m5/<SYM>.pkl.gz   5-min bars, index = bar START in America/New_York, open/high/low/close/volume
         daily/<SYM>.csv   daily bars indexed by date
         gapdays.csv       symbol,date,prior_close,open,gap_pct for daily open >= 3% above the prior close
                           (same rule as pull.py GAP_PRESCREEN_PCT), dates GAP_START..GAP_END
         prep_log.csv      per symbol: bars, first/last, gap days
bt.py then reads this folder when bt.DATA points at it (backtest/open_window_ts.py does that). Nothing here
touches the Schwab files in backtest/data/.
"""
from __future__ import annotations

import csv
import datetime as dt
import os
import sys
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
SRC = Path(os.environ.get("TS_STORE") or HERE / "data" / "tradestation")
DST = SRC / "bt_data"
GAP_PCT = 3.0
GAP_START, GAP_END = dt.date(2023, 1, 1), dt.date(2026, 10, 27)
ET = "America/New_York"


def latest_csv(folder: Path):
    files = sorted(folder.glob("*.csv"))
    return files[-1] if files else None


def load_5m(p: Path) -> pd.DataFrame:
    d = pd.read_csv(p)
    end = pd.to_datetime(d["TimeStamp"], utc=True)
    idx = (end - pd.Timedelta(minutes=5)).dt.tz_convert(ET)
    out = pd.DataFrame({"open": d["Open"].astype(float).values, "high": d["High"].astype(float).values,
                        "low": d["Low"].astype(float).values, "close": d["Close"].astype(float).values,
                        "volume": d["TotalVolume"].astype(float).values}, index=pd.DatetimeIndex(idx, name=None))
    return out[~out.index.duplicated(keep="last")].sort_index()


def load_1d(p: Path) -> pd.DataFrame:
    d = pd.read_csv(p)
    # Daily TimeStamp is the session's UTC close stamp; its ET date is the session date.
    dates = pd.to_datetime(d["TimeStamp"], utc=True).dt.tz_convert(ET).dt.date
    out = pd.DataFrame({"open": d["Open"].astype(float).values, "high": d["High"].astype(float).values,
                        "low": d["Low"].astype(float).values, "close": d["Close"].astype(float).values,
                        "volume": d["TotalVolume"].astype(float).values}, index=pd.DatetimeIndex(pd.to_datetime(dates)))
    return out[~out.index.duplicated(keep="last")].sort_index()


def gap_rows(sym: str, d: pd.DataFrame) -> list:
    pc = d["close"].shift(1)
    g = (d["open"] / pc - 1) * 100
    sel = (g >= GAP_PCT) & (d.index >= pd.Timestamp(GAP_START)) & (d.index <= pd.Timestamp(GAP_END))
    return [{"symbol": sym, "date": i.date().isoformat(), "prior_close": round(float(pc[i]), 4),
             "open": round(float(d.loc[i, "open"]), 4), "gap_pct": round(float(g[i]), 4)} for i in d.index[sel]]


def main():
    if not SRC.is_dir():
        raise SystemExit(f"no TradeStation bars at {SRC}: put <SYM>/1d and <SYM>/5m CSV files there or set TS_STORE")
    syms = sorted(p.name for p in SRC.iterdir() if p.is_dir() and p.name != "bt_data")
    (DST / "m5").mkdir(parents=True, exist_ok=True)
    (DST / "daily").mkdir(parents=True, exist_ok=True)
    gaps, log = [], []
    for s in syms:
        p5, p1 = latest_csv(SRC / s / "5m"), latest_csv(SRC / s / "1d")
        rec = {"symbol": s, "m5_bars": 0, "m5_first": "", "m5_last": "", "daily_bars": 0, "gap_days": 0}
        if p1:
            d = load_1d(p1)
            d.to_csv(DST / "daily" / f"{s.replace('/', '_')}.csv")
            rows = gap_rows(s, d)
            gaps += rows
            rec.update(daily_bars=len(d), gap_days=len(rows))
        if p5:
            b = load_5m(p5)
            b.to_pickle(DST / "m5" / f"{s.replace('/', '_')}.pkl.gz", compression="gzip")
            rec.update(m5_bars=len(b), m5_first=str(b.index[0]), m5_last=str(b.index[-1]))
        log.append(rec)
        print(s, rec["m5_bars"], rec["daily_bars"], rec["gap_days"], flush=True)
    pd.DataFrame(gaps, columns=["symbol", "date", "prior_close", "open", "gap_pct"]).to_csv(DST / "gapdays.csv",
                                                                                         index=False)
    with open(DST / "prep_log.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(log[0]))
        w.writeheader()
        w.writerows(log)
    print(f"{len(syms)} symbols, {len(gaps)} gap days -> {DST}")


if __name__ == "__main__":
    sys.exit(main())
