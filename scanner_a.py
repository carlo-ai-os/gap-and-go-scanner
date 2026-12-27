"""Scanner A: premarket gappers, every 5 min 8:00-9:25 ET (thresholds in config.py).

Live: batch quotes for the universe -> gap >= 3% vs prior close, price >= $3 -> for those only,
today's premarket 5-min bars give premarket volume (>= 20K) and the premarket high.
Writes data/gappers_YYYY-MM-DD.json every run; Telegram list at 9:00 and a final one at 9:25.

Replay (run.py --at): Schwab has no historical quotes, so the daily open gap >= 2% picks the
names, and their premarket bars (closed by the replay time) give the gap, volume and high.
"""
from __future__ import annotations

import datetime as dt
import json

import pandas as pd

import config as C
import health
import notify
import gap_and_go
from market_calendar import at, now_et, previous_trading_day


def gappers_path(day: dt.date):
    """Live: data/gappers_<day>.json. Under --dry-run / --at: data/dryrun/...."""
    return C.out_path(f"gappers_{day.isoformat()}.json")


def prefilter(rows: list, quotes: dict) -> list:
    """Loose quote-level pass: price >= $3 and gap >= 3% - slack against EITHER quote field
    (closePrice can be a day stale). Returns the universe rows to resolve. Pure."""
    out = []
    for r in rows:
        q = quotes.get(r["schwab_symbol"])
        if not q or not q.get("last"):
            continue
        last = float(q["last"])
        if last < C.MIN_PRICE:
            continue
        refs = [float(x) for x in (q.get("regular_last"), q.get("prev_close")) if x]
        if any(x > 0 and gap_and_go.gap_pct(last, x) >= C.GAP_MIN_PCT - C.PRIOR_CLOSE_PREFILTER_SLACK for x in refs):
            out.append(r)
    return out


def screen(rows: list, quotes: dict, daily_close: dict) -> tuple:
    """Exact gap screen. Prior close = the previous session's daily-bar close (daily_close[sym]);
    fallback regular.regularMarketLastPrice; never the quote's closePrice.
    Returns (candidates, mismatches, no_prior): mismatches = symbols whose daily close and
    regular_last differ by > PRIOR_CLOSE_MAX_MISMATCH_PCT (the daily bar is used). Pure."""
    out, mismatch, no_prior = [], [], []
    for r in prefilter(rows, quotes):
        s = r["schwab_symbol"]
        q = quotes[s]
        last, reg, dly = float(q["last"]), q.get("regular_last"), daily_close.get(s)
        if dly and reg and abs(float(reg) / float(dly) - 1) * 100 > C.PRIOR_CLOSE_MAX_MISMATCH_PCT:
            mismatch.append(s)
        pc = float(dly) if dly else (float(reg) if reg else None)
        if not pc or pc <= 0:
            no_prior.append(s)
            continue
        g = gap_and_go.gap_pct(last, pc)
        if g >= C.GAP_MIN_PCT:
            out.append({"symbol": r["symbol"], "schwab_symbol": s, "price": last, "prev_close": pc,
                        "prior_close_source": "daily" if dly else "regular_last",
                        "gap_pct": round(g, 2), "market_cap": int(float(r["market_cap"])),
                        "trade_time": q.get("trade_time")})
    return out, mismatch, no_prior


def bars_empty() -> pd.DataFrame:
    from market_calendar import ET
    return pd.DataFrame(columns=["open", "high", "low", "close", "volume"], index=pd.DatetimeIndex([], tz=ET))


def traded_today(c: dict, day: dt.date) -> bool:
    """The quote proves a trade on `day` at or after 04:00 ET."""
    t = c.get("trade_time")
    return bool(t) and t.date() == day and t.time() >= dt.time(4, 0)


def finish(cands: list, bars_by_sym: dict, day: dt.date, upto: dt.datetime, no_data: list = None,
           no_pm_trades: list = None) -> list:
    """Add premarket volume / high from bars closed by `upto`; keep volume >= 20K. Pure.
    No premarket bars is a DATA fault (`no_data`) only when the quote proves a trade
    today since 04:00. Otherwise the name simply has no premarket trades (e.g. an after-hours
    mover that has not traded since): it goes into `no_pm_trades`, not FAILED."""
    out = []
    for c in cands:
        b = bars_by_sym.get(c["schwab_symbol"])
        if b is None or b.empty or gap_and_go.premarket_bars(b, day, upto).empty:
            if c["schwab_symbol"] in bars_by_sym:
                if traded_today(c, day):
                    if no_data is not None:
                        no_data.append(c["schwab_symbol"])
                elif no_pm_trades is not None:
                    no_pm_trades.append(c["schwab_symbol"])
            continue
        vol = gap_and_go.premarket_volume(b, day, upto)
        if vol < C.PM_MIN_VOLUME:
            continue
        c = dict(c, pm_volume=int(vol), pm_high=gap_and_go.premarket_high(b, day, upto))
        out.append(c)
    out.sort(key=lambda c: -c["gap_pct"])
    return out[:C.MAX_GAPPERS] if C.MAX_GAPPERS else out


def no_bars_outage(no_data: list, n_candidates: int, control_ok: bool = False):
    """Decide whether names with no premarket bars mean an outage. Returns the FAILED reason or None. Pure.

    A name whose quote shows a trade today but whose 5-min history has no premarket bar has normally
    traded odd lots only: Schwab builds no candle for those. It can't reach the 20K premarket volume, so
    it is an info note. An outage hits most names at once, so only a share above NO_BARS_OUTAGE_SHARE is
    a FAILED.
    n_candidates  gap candidates whose quote shows a trade today. Names with no trade today can never be
                  in no_data, so they are left out of the denominator.
    control_ok    the liquid control C.NO_BARS_CONTROL_SYMBOL returned premarket bars in the same run, so
                  the feed is up and the missing names are thin: never an outage."""
    if not no_data or control_ok:
        return None
    share = len(no_data) / max(n_candidates, 1)
    if share > C.NO_BARS_OUTAGE_SHARE and len(no_data) >= C.NO_BARS_OUTAGE_MIN_NAMES:
        return (f"{len(no_data)}/{n_candidates} gap candidates ({share:.0%} > {C.NO_BARS_OUTAGE_SHARE:.0%}) with no "
                f"premarket bars from Schwab although the quote shows a trade today (outage?): " + ", ".join(no_data[:20]))
    return None


def _vol(v: float) -> str:
    return f"{v / 1e6:.1f}M" if v >= 1e6 else f"{v / 1e3:.0f}K"


def list_text(gappers: list, day: dt.date, label: str, n_checked: int) -> str:
    """Phone layout: a heading, the filter in one line, an aligned table."""
    head = [f"📋 <b>Gappers {label} ET</b>  ·  {day:%a %m/%d}",
            f"{len(gappers)} of {n_checked:,}  ·  gap ≥{C.GAP_MIN_PCT:g}%  ·  ≥${C.MIN_PRICE:g}  ·  "
            f"PM vol ≥{C.PM_MIN_VOLUME // 1000}K"]
    if not gappers:
        return "\n".join(head + ["", "No gappers today."])
    rows = [f"{'':6}{'Gap':>7}{'Price':>9}{'PMvol':>7}{'PMH':>9}"]
    for g in gappers[:C.LIST_SHOW_TOP]:
        pmh = f"{g['pm_high']:.2f}" if g.get("pm_high") else "-"
        rows.append(f"{notify.esc(g['symbol']):<6}{g['gap_pct']:>+6.1f}%{g['price']:>9.2f}"
                    f"{_vol(g['pm_volume']):>7}{pmh:>9}")
    out = head + ["<pre>" + "\n".join(rows) + "</pre>"]
    if len(gappers) > C.LIST_SHOW_TOP:
        out.append(f"+{len(gappers) - C.LIST_SHOW_TOP} more (all go to the entry check)")
    out.append("<i>Entry check runs 10:05–15:30 ET</i>")
    return "\n".join(out)


def write(day, now, gappers, n_checked, extra=None):
    C.DATA.mkdir(parents=True, exist_ok=True)
    doc = {"date": day.isoformat(), "as_of": now.isoformat(), "n_checked": n_checked,
           "spec": {"gap_min_pct": C.GAP_MIN_PCT, "min_price": C.MIN_PRICE, "pm_min_volume": C.PM_MIN_VOLUME,
                    "min_market_cap": C.UNIVERSE_MIN_MARKET_CAP},
           "gappers": gappers}
    if extra:
        doc.update(extra)
    p = gappers_path(day)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, indent=1, default=str))
    tmp.replace(p)


def load(day: dt.date) -> dict:
    """The day's gappers. A dry run reads its own file first, then the live one (read-only)."""
    for p in (gappers_path(day), C.DATA / f"gappers_{day.isoformat()}.json"):
        if p.exists():
            return json.loads(p.read_text())
    return {}


def coverage_problem(n_requested: int, quotes: dict, day: dt.date):
    """None when the quote set is usable, else a reason. Pure."""
    n = len(quotes)
    if n_requested and n < C.QUOTE_MIN_COVERAGE * n_requested:
        return f"quotes {n}/{n_requested} returned (< {C.QUOTE_MIN_COVERAGE:.0%})"
    not_today = sum(1 for v in quotes.values() if not v.get("quote_time") or v["quote_time"].date() != day)
    if n and not_today > C.QUOTE_MAX_NOT_TODAY * n:
        return f"{not_today}/{n} quotes not stamped today (> {C.QUOTE_MAX_NOT_TODAY:.0%})"
    return None


def send_lists_if_due(now, state, gappers, n_checked):
    day = now.date()
    if now >= at(day, C.LIST_FINAL_AT) and not state.get("list_final"):
        notify.send(list_text(gappers, day, C.LIST_FINAL_AT + " final", n_checked), "Gappers")
        state["list_final"] = state["list_first"] = now.isoformat()
    elif now >= at(day, C.LIST_FIRST_AT) and not state.get("list_first"):
        notify.send(list_text(gappers, day, C.LIST_FIRST_AT, n_checked), "Gappers")
        state["list_first"] = now.isoformat()


def run_live(now: dt.datetime, state: dict, log) -> str:
    import schwab_data as S
    import universe
    day = now.date()
    rows = universe.load()
    if not rows:
        raise RuntimeError("data/universe.csv missing or empty")
    q = S.quotes([r["schwab_symbol"] for r in rows])
    stale = [s for s, v in q.items() if not v.get("quote_time") or v["quote_time"].date() != day]
    problem = coverage_problem(len(rows), q, day)
    if problem:                                    # keep going on what came back, but never silently
        health.failed(state, "scanner_a quotes", problem, now, key="scanner_a|coverage")
    pre = prefilter(rows, q)
    prev_day = previous_trading_day(day)
    dclose, dframes, bad = {}, {}, []
    for r in pre:                                  # prior close from the daily bar
        s = r["schwab_symbol"]
        try:
            d = S.daily_cached(s, day)
            dframes[s] = d
            row = d[d.index == pd.Timestamp(prev_day)]
            dclose[s] = float(row["close"].iloc[0]) if not row.empty else None
        except Exception as e:
            bad.append(f"{s} ({type(e).__name__})")
    cands, mismatch, no_prior = screen(rows, q, dclose)
    missing_daily = [s for s, v in dclose.items() if v is None]
    # a name whose daily bars are sparse (universe.sparse_daily) simply did not
    # trade the prior session; that is an info note in the run line, not a FAILED
    thin_daily = [s for s in missing_daily if universe.sparse_daily(dframes.get(s), day)]
    missing_daily = [s for s in missing_daily if s not in thin_daily]
    if mismatch or missing_daily:
        msg = []
        if mismatch:
            msg.append(f"{len(mismatch)} prior-close mismatch (daily bar vs regularMarketLastPrice > "
                       f"{C.PRIOR_CLOSE_MAX_MISMATCH_PCT}%, daily used): " + ", ".join(mismatch[:20]))
        if missing_daily:
            msg.append(f"{len(missing_daily)} with no {prev_day} daily bar (regularMarketLastPrice used): "
                       + ", ".join(missing_daily[:20]))
        health.failed(state, "scanner_a data", "; ".join(msg), now,
                      key="scanner_a|prior_close|" + ",".join(sorted(mismatch + missing_daily)))
    bars = {}
    for c in cands:                                # one bad ticker never stops the scan
        try:
            if now <= at(day, C.PM_WINDOW_START):      # before 04:00 there is no premarket yet (and Schwab
                bars[c["schwab_symbol"]] = gap_and_go.closed_bars(bars_empty(), now)   # rejects start > end)
                continue
            bars[c["schwab_symbol"]] = S.intraday(c["schwab_symbol"], at(day, C.PM_WINDOW_START), now)
        except Exception as e:
            bad.append(f"{c['schwab_symbol']} ({type(e).__name__})")
    if bad:
        health.failed(state, "scanner_a symbols", f"{len(bad)} skipped: " + ", ".join(bad[:20]), now,
                      key="scanner_a|symbols|" + ",".join(sorted(bad)))
    no_data, no_pm = [], []
    gappers = finish(cands, bars, day, now, no_data, no_pm)
    n_traded = len(cands) - len(no_pm)             # traded-today candidates only
    control_ok = None                              # None = not asked (no missing names, or before 04:00)
    if no_data and now > at(day, C.PM_WINDOW_START):
        try:                                       # a liquid control rules an outage in or out
            control_ok = len(S.intraday(C.NO_BARS_CONTROL_SYMBOL, at(day, C.PM_WINDOW_START), now)) > 0
        except Exception:
            control_ok = False
    outage = no_bars_outage(no_data, n_traded, bool(control_ok))
    thin_not_outage = bool(control_ok) and no_bars_outage(no_data, n_traded) is not None
    if outage:                                     # FAILED only on a likely outage
        health.failed(state, "scanner_a data", outage, now, key="scanner_a|no_bars_outage")
    write(day, now, gappers, len(rows), {"prefilter": len(pre), "quote_level_candidates": len(cands),
                                         "quotes_returned": len(q), "quotes_not_today": len(stale),
                                         "skipped_symbols": bad, "no_bars": no_data, "no_bars_control_ok": control_ok,
                                         "no_premarket_trades": no_pm,
                                         "prior_close_mismatch": mismatch, "no_prior_daily_bar": missing_daily,
                                         "no_prior_close": no_prior, "quote_problem": problem,
                                         "thin_daily_history": thin_daily})
    state["n_checked"], state["n_gappers"] = len(rows), len(gappers)
    send_lists_if_due(now, state, gappers, len(rows))
    return (f"scanner_a {len(q)}/{len(rows)} quotes, {len(pre)} prefilter, {len(cands)} gap>=3%, "
            f"{len(gappers)} gappers"
            + (f", {len(bad)} skipped" if bad else "")
            + ((f", FAILED {len(no_data)}/{len(cands) - len(no_pm)} no bars" if outage else
                f", info: {len(no_data)} no premarket bars "
                + (f"({C.NO_BARS_CONTROL_SYMBOL} has bars: thin names, not an outage)" if thin_not_outage
                   else "(odd-lot prints only?)") + f": {', '.join(no_data[:10])}")
               if no_data else "")
            + (f", {len(no_pm)} no premarket trades" if no_pm else "")
            + (f", {len(mismatch)} prior-close mismatch" if mismatch else "")
            + (f", info: {len(thin_daily)} thin daily history, no prior-day bar ({', '.join(thin_daily[:10])})"
               if thin_daily else "")
            + (f", {problem}" if problem else ""))


def replay(day: dt.date, upto: dt.datetime, log, bars_cache: dict) -> tuple:
    """(gappers, n_checked). bars_cache is filled with 30-day 5-min bars per candidate."""
    import schwab_data as S
    import universe
    rows = universe.load()
    prev = previous_trading_day(day)
    cands = []
    for r in rows:
        d = S.daily_cached(r["schwab_symbol"], now_et().date())
        if d.empty:
            continue
        today = d[d.index == pd.Timestamp(day)]
        p = d[d.index == pd.Timestamp(prev)]
        if today.empty or p.empty:
            continue
        pc, o = float(p["close"].iloc[0]), float(today["open"].iloc[0])
        if o >= C.MIN_PRICE and gap_and_go.gap_pct(o, pc) >= C.REPLAY_PREFILTER_GAP_PCT:
            cands.append((r, pc))
    log(f"replay prefilter: {len(cands)} names with daily open gap >= {C.REPLAY_PREFILTER_GAP_PCT}%")
    out = []
    for r, pc in cands:
        s = r["schwab_symbol"]
        if s not in bars_cache:
            try:
                bars_cache[s] = S.intraday(s, at(day, "04:00") - dt.timedelta(days=C.RVOL_HISTORY_CALENDAR_DAYS),
                                           at(day, "20:00"))
            except Exception as e:
                log(f"replay: {s} skipped ({type(e).__name__})")
                continue
        last = gap_and_go.premarket_last(bars_cache[s], day, upto)
        if last is None or last < C.MIN_PRICE:
            continue
        g = gap_and_go.gap_pct(last, pc)
        if g >= C.GAP_MIN_PCT:
            out.append({"symbol": r["symbol"], "schwab_symbol": s, "price": last, "prev_close": pc,
                        "gap_pct": round(g, 2), "market_cap": int(float(r["market_cap"]))})
    return finish(out, bars_cache, day, upto), len(rows)
