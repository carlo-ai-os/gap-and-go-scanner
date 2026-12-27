"""Scanner B: the gap and go check, every 5 min 10:05-15:30 ET, on the day's gappers.

All six filters (gap_and_go.evaluate) must pass on the last closed 5-min bar. One alert per ticker
per day: price, stop (low of day - 1%), 1R, the 0.75R / 1R levels, a size at 1% risk capped
at 10% of the reference account, the news tag and, with an Exa key,
the catalyst line. Alerts only: nothing here places orders.
"""
from __future__ import annotations

import datetime as dt

import pandas as pd

import catalyst
import config as C
import econ_calendar
import health
import notify
import gap_and_go
from market_calendar import at, session_close


NEWS_UNAVAILABLE = "⚠ news check unavailable (calendar feed down or not covering this week)"
PIN_TAG = "⚠ tight range after big gap, possible buyout"


def pin_ratio(ev: dict):
    """(RTH high - RTH low so far) / (open - prior close); None when there is no up-gap. INFO only."""
    o, pc = ev.get("open"), ev.get("prior_close")
    if o is None or pc is None or o <= pc:
        return None
    return (ev["rth_high"] - ev["lod"]) / (o - pc)


def news_tags(decide_at: dt.datetime, events: list, weeks=None) -> list:
    """An unknown calendar is said out loud, never shown as 'no news'.
    `weeks` = the weeks the raw feed covered: a quiet week is known, not unknown."""
    if not econ_calendar.covers(decide_at.date(), events, weeks):
        return [NEWS_UNAVAILABLE]
    return econ_calendar.tags(decide_at, events)


def data_fault(ev: dict, daily, decide_at: dt.datetime):
    """A reason that is a DATA problem, not a rule fail; None otherwise. Pure.
    Halts and feed gaps look the same in bars, so those two classes say "halt or feed"."""
    if daily is None or len(daily) == 0:
        return "no daily bars"
    reasons = ev.get("reasons") or [""]
    first = reasons[0]
    if first.startswith("no closed regular-hours bar") and decide_at.time() >= dt.time(10, 15):
        return "no regular-hours bars (halt or feed)"   # before 10:15 a late open (halt) is normal
    if first.startswith("signal bar stale"):
        return "stale bars (halt or feed)"
    if any(r.startswith("I1 no premarket bars") for r in reasons):
        return "no premarket bars for a listed gapper"   # a gapper has >= 20K premarket volume by definition
    prior = len(daily[daily.index < pd.Timestamp(decide_at.date())])
    if prior >= C.I3_RVOL_LOOKBACK and any(r.startswith("I3 RVOL baseline unavailable") for r in reasons):
        return "intraday history short (daily history is long enough)"
    return None


def build_alert(sym: str, ev: dict, decide_at: dt.datetime, n_today: int, news: list) -> dict:
    price, stop = ev["price"], ev["stop"]
    R = price - stop
    shares = gap_and_go.size_shares(price, stop)
    return {
        "date": ev["day"], "symbol": sym, "alert_time": decide_at.strftime("%H:%M"),
        "signal_bar": ev["signal_bar"], "price": round(price, 4), "lod": round(ev["lod"], 4),
        "stop": round(stop, 4), "R": round(R, 4),
        "level_0_75R": round(price + C.PARTIAL_R * R, 4), "level_1R": round(price + C.BREAKEVEN_R * R, 4),
        "shares": shares, "position_usd": round(shares * price, 2), "risk_usd": round(shares * R, 2),
        "gap_pct": round(ev["values"]["D3"], 2), "rvol": round(ev["values"]["I3"], 2),
        "pm_high": ev["values"]["I1"], "hod_before": ev["values"]["I2"],
        "prior_high": ev["values"]["D1"], "sma200": round(ev["values"]["D2"], 4),
        "n_today": n_today, "over_daily_cap": n_today > C.MAX_TRADES_PER_DAY,
        "news": news,
        "pin_ratio": None if pin_ratio(ev) is None else round(pin_ratio(ev), 3),
        "vwap": None if ev.get("vwap") is None else round(ev["vwap"], 4),
        "vwap_pct": None if not ev.get("vwap") else round((price / ev["vwap"] - 1) * 100, 2),
        "info": [PIN_TAG] if (pin_ratio(ev) is not None and pin_ratio(ev) < C.BUYOUT_PIN_RATIO) else [],
        **ema_trail_levels(price, ev["lod"], ev["values"]["I1"]),
    }


def ema_trail_levels(price: float, lod: float, pmh) -> dict:
    """Second exit set "EMA-trail" (config EMA_TRAIL_*): stop 1% below the lower of the premarket
    high and the low of day (gap_and_go.initial_stop, the backtest's ema_trail stop), +1R / +2R levels, and the
    same 1% risk / 10% cap size on this 1R. Entries are unchanged. Pure."""
    stop = gap_and_go.initial_stop(lod, pmh, gap_and_go.STOP_RULE[C.EMA_TRAIL_EXIT_MODE])
    R = price - stop
    t1, t2 = gap_and_go.EXIT_TARGETS_R[C.EMA_TRAIL_EXIT_MODE]
    shares = gap_and_go.size_shares(price, stop)
    return {"ema_stop": round(stop, 4), "ema_R": round(R, 4), "ema_level_1R": round(price + t1 * R, 4),
            "ema_level_2R": round(price + t2 * R, 4), "ema_shares": shares,
            "ema_position_usd": round(shares * price, 2), "ema_risk_usd": round(shares * R, 2)}


def play_size_line(price: float, R: float) -> str:
    """Fixed-dollar position sizes (C.PLAY_SIZES_USD): whole shares at the alert price and the $ lost at the stop."""
    parts = []
    for usd in C.PLAY_SIZES_USD:
        sh = int(usd // price) if price > 0 else 0
        parts.append(f"{sh} sh ${usd / 1000:.0f}K (risk ${sh * R:,.0f})")
    return "📦 " + "  ·  ".join(parts)


def alert_text(a: dict) -> str:
    """Phone layout: the ticker and the action on the
    first line, then the stop and size, one block per exit set, the context last."""
    e = notify.esc
    lines = [
        f"🟢 <b>{e(a['symbol'])}</b>  BUY ~${a['price']:.2f}",
        f"🛑 Stop ${a['stop']:.2f}  (LOD ${a['lod']:.2f} −1%)  ·  1R ${a['R']:.2f}",
        play_size_line(a["price"], a["R"]),
        "",
        "🎯 <b>Swing-trail exits</b>",
        f"⅓ at ${a['level_0_75R']:.2f} (0.75R)",
        f"stop → breakeven at ${a['level_1R']:.2f} (1R)",
    ]
    if a.get("ema_stop") is not None:                 # second exit set
        same = abs(a["ema_stop"] - a["stop"]) < 0.005
        lines += ["", "🎯 <b>EMA-trail exits</b>"]
        if not same:                                 # its own stop and size only when they differ
            lines += [f"🛑 Stop ${a['ema_stop']:.2f}  (lower of PMH/LOD −1%)  ·  1R ${a['ema_R']:.2f}",
                      play_size_line(a["price"], a["ema_R"])]
        lines += [f"⅓ at ${a['ema_level_1R']:.2f} (+1R)",
                  f"⅓ at ${a['ema_level_2R']:.2f} (+2R)",
                  "⅓ trails the 21-EMA"]
    lines += ["", f"📊 Gap {a['gap_pct']:+.1f}%  ·  RVOL {a['rvol']:.1f}×",
              f"PMH {a['pm_high']:.2f}  ·  HOD {a['hod_before']:.2f}"]
    if a.get("vwap") is not None:                    # info only
        side = "above" if a["vwap_pct"] >= 0 else "below"
        lines.append(f"VWAP ${a['vwap']:.2f}  ·  price {a['vwap_pct']:+.1f}% {side}")
    if a["over_daily_cap"]:
        lines.append(f"⚠️ #{a['n_today']} today: past the limit of {C.MAX_TRADES_PER_DAY} trades a day")
    lines += ["📰 " + e(t) for t in a["news"]]
    if a.get("catalyst"):                            # info only: why the stock is moving, with its source
        lines.append(e(a["catalyst"]))
    lines += ["ℹ️ " + e(t) + f" (range/gap {a['pin_ratio']:.2f}, info only)" for t in a.get("info", [])]
    lines.append(f"<i>Gap and go alert #{a['n_today']} · {a['alert_time']} ET · no order placed</i>")
    return "\n".join(lines)


def check(day, decide_at, gapper_syms, bars_by_sym, daily_by_sym, already: set, n_before: int,
          events: list, weeks=None) -> tuple:
    """Evaluate every gapper not yet alerted. Returns (new alerts, {sym: evaluation}); an
    evaluation with a "data_fault" key failed on data, not on the rules. Pure."""
    close = session_close(day)
    alerts, evals = [], {}
    n = n_before
    for sym in gapper_syms:
        if sym in already:
            continue
        b, d = bars_by_sym.get(sym), daily_by_sym.get(sym)
        if b is None or d is None:
            evals[sym] = {"pass": False, "reasons": ["no data"], "data_fault": "no data"}
            continue
        ev = gap_and_go.evaluate(d, b, day, decide_at, close)
        fault = data_fault(ev, d, decide_at)
        if fault:
            ev["data_fault"] = fault
        evals[sym] = ev
        if ev["pass"]:
            n += 1
            alerts.append(build_alert(sym, ev, decide_at, n, news_tags(decide_at, events, weeks)))
    return alerts, evals


def in_window(now: dt.datetime) -> bool:
    """True when the last closed 5-min bar ends inside the entry window."""
    day = now.date()
    earliest, latest = gap_and_go.entry_window(day, session_close(day))
    return at(day, earliest) <= now < at(day, latest) + gap_and_go.BAR


def run_live(now: dt.datetime, state: dict, log) -> str:
    import scanner_a
    import schwab_data as S
    day = now.date()
    g = scanner_a.load(day)
    if not g and state.get("scanner_a_skipped") == "token":
        # A skipped for a lapsed login is a known cause, not a fault.
        # One plain message for the day, then quiet; any other missing file still raises.
        if state.get("b_no_list_notified") != day.isoformat():
            notify.send("⏸️ <b>No scan today</b>\nScanner A was skipped (Schwab login lapsed this morning), so "
                        "there is no gapper list for the entry check. Back tomorrow.", "Gap scanner")
            state["b_no_list_notified"] = day.isoformat()
        return "scanner_b skipped: no gappers (A skipped: Schwab login)"
    if not g:
        raise RuntimeError(f"no gappers file for {day} (scanner A did not run)")
    syms = [x["schwab_symbol"] for x in g["gappers"]]
    already = set(state.get("alerted", []))
    todo = [s for s in syms if s not in already]
    bars, daily, bad = {}, {}, []
    for s in todo:                                 # one bad ticker never stops the check
        try:
            daily[s] = S.daily_cached(s, day)
            bars[s] = S.intraday(s, now - dt.timedelta(days=C.RVOL_HISTORY_CALENDAR_DAYS), now)
        except Exception as e:
            daily.pop(s, None)
            bad.append(f"{s} ({type(e).__name__})")
    if bad:
        health.failed(state, "scanner_b symbols", f"{len(bad)} not checked: " + ", ".join(bad[:20]), now,
                      key="scanner_b|symbols|" + ",".join(sorted(s.split(" ")[0] for s in bad)))
    events, note = econ_calendar.all_events()
    alerts, evals = check(day, now, [s for s in todo if s in bars], bars, daily, already, len(already), events,
                          econ_calendar.covered_weeks())
    faults = {s: e["data_fault"] for s, e in evals.items() if e.get("data_fault")}
    if faults:
        health.failed(state, "scanner_b data", f"{len(faults)} gappers failed on data, not rules: "
                      + ", ".join(f"{s} ({r})" for s, r in sorted(faults.items())[:20]), now,
                      key="scanner_b|data|" + ",".join(sorted(faults)))
    why = catalyst.lines_for([a["symbol"] for a in alerts], log)   # a tag: {} when off, slow or failing
    for a in alerts:
        if a["symbol"] in why:
            a["catalyst"] = why[a["symbol"]]
        notify.send(alert_text(a), f"Gap and go {a['symbol']}")
        state.setdefault("alerted", []).append(a["symbol"])
        state.setdefault("alerts", []).append(a)
    passed = {k: sum(1 for e in evals.values() if e.get("filters", {}).get(k)) for k in
              ("D1", "D2", "D3", "I1", "I2", "I3")}
    return (f"scanner_b {len(todo)} checked, {len(alerts)} alerts; pass counts "
            + " ".join(f"{k}{v}" for k, v in passed.items()) + f"; calendar {note}"
            + (f"; {len(bad)} not checked" if bad else "") + (f"; {len(faults)} data faults" if faults else ""))
