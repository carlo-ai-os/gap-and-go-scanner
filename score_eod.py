"""End of day (16:30 ET): score each alert with the swing-trail exits on 5-min bars.

Entry = the open of the 5-min bar after the alert's signal bar. Exits: gap_and_go.simulate_exits,
the same function the backtest imports, with the frozen backtest/RULES.md conventions and
costs (0.05% per side, the 0.75R limit unslipped). Beside each alert: the RULES.md baseline
(same stop, no partial/BE/trail, flat 15:51) and the random-entry control on the same
ticker-day (RULES.md §10). Appends to data/alerts.csv and sends a one-line daily result.
On the last trading day of each week, once >= 30 alerts are scored, the two live kill rules
are checked and reported.

Two exit sets score every alert, one alerts.csv row each, tagged `rule_set`:
  "swing-trail"  the score of record above (a row with no rule_set is this set: back-compat)
  "EMA-trail"    gap_and_go.simulate_exits(mode="ema_trail"), called exactly as the
                 backtest grid's exit set P (stop 1% below the lower of PMH and LOD, 1/3 at +1R,
                 1/3 at +2R, last 1/3 on the 21-EMA of 5-min closes warmed up on prior sessions)
The baseline and the random control are computed per set; the kill rules run per set.
"""
from __future__ import annotations

import csv
import datetime as dt
import zlib

import config as C
import notify
import gap_and_go
from market_calendar import at, is_last_trading_day_of_week, session_close

FIELDS = ["date", "symbol", "alert_time", "n_today", "over_daily_cap", "signal_price", "entry_time", "entry",
          "stop", "R", "shares", "gap_pct", "rvol", "vwap", "vwap_pct", "news", "info", "exit_time",
          "r_net", "r_gross", "exits", "ambiguous", "r_baseline_net", "r_random_mean", "random_n",
          "mfe_r", "mae_r", "status", "rule_set", "pm_high", "lod", "ema_warmup_sessions"]
RULE_SETS = (C.SWING_TRAIL_SET, C.EMA_TRAIL_SET)


def rule_set_of(row: dict) -> str:
    """A row written before the rule_set column existed (missing or blank) is the swing-trail set."""
    return row.get("rule_set") or C.SWING_TRAIL_SET


def ema_trail_stop(a: dict):
    """The alert's EMA-trail stop; an alert saved without one has it rebuilt from
    the alert's low of day and premarket high the same way (gap_and_go.initial_stop)."""
    if a.get("ema_stop") is not None:
        return float(a["ema_stop"])
    if a.get("lod") is None:
        return None
    return gap_and_go.initial_stop(float(a["lod"]), a.get("pm_high"), gap_and_go.STOP_RULE[C.EMA_TRAIL_EXIT_MODE])


def score_alert(a: dict, day_rth, draws: int = C.RANDOM_CONTROL_DRAWS) -> dict:
    """swing-trail set. day_rth: regular-hours 5-min bars of the alert's day. Pure."""
    day = dt.date.fromisoformat(a["date"])
    close = session_close(day)
    fc = gap_and_go.force_close_time(day, close)
    row = {k: a.get(k) for k in ("date", "symbol", "alert_time", "n_today", "over_daily_cap", "stop",
                                 "shares", "gap_pct", "rvol", "vwap", "vwap_pct")}
    row["signal_price"], row["news"] = a["price"], " | ".join(a.get("news", []))
    row["info"] = " | ".join(a.get("info", []))
    row["rule_set"] = C.SWING_TRAIL_SET
    idx = gap_and_go.entry_index_after_signal(day_rth, a["signal_bar"])
    if idx is None:
        row["status"] = "no_entry_bar"
        return row
    kw = dict(force_close=fc, slippage_pct=C.SLIPPAGE_PCT_PER_SIDE, commission_per_share=C.COMMISSION_PER_SHARE)
    rj = gap_and_go.simulate_exits(day_rth, idx, a["stop"], mode="swing_trail", **kw)
    if rj["status"] != "ok":
        row["status"] = rj["status"]
        return row
    base = gap_and_go.simulate_exits(day_rth, idx, a["stop"], mode="baseline", **kw)
    seed = zlib.crc32(f"{a['date']}|{a['symbol']}".encode())
    rnd = gap_and_go.random_entry_control(day_rth, day, n=draws, seed=seed, close=close,
                                   slippage_pct=C.SLIPPAGE_PCT_PER_SIDE)
    row.update(entry_time=rj["entry_time"], entry=round(rj["entry"], 4), R=round(rj["R"], 4),
               r_net=round(rj["r_multiple"], 3), r_gross=round(rj["gross_r"], 3),
               exits="; ".join(f"{e['time']} {e['reason']} {e['fraction']:.2f}@{e['fill']:.2f}" for e in rj["exits"]),
               ambiguous=rj["ambiguous"], exit_time=rj["exits"][-1]["time"], r_baseline_net=round(base["r_multiple"], 3),
               r_random_mean=round(sum(rnd) / len(rnd), 3) if rnd else None, random_n=len(rnd),
               mfe_r=round(rj["mfe_r"], 2), mae_r=round(rj["mae_r"], 2), status="ok")
    return row


def score_alert_ema(a: dict, bars, draws: int = C.RANDOM_CONTROL_DRAWS) -> dict:
    """EMA-trail set. bars: 5-min bars of the alert's day PLUS earlier sessions (the 21-EMA warm-up).
    Same entry (next bar's open after the signal bar), costs and force close as swing-trail; the
    exits, the baseline and the random control use ema_trail's stop and the warmed EMA, as the backtest
    grid does (backtest/run_grid.py). Pure."""
    day = dt.date.fromisoformat(a["date"])
    close = session_close(day)
    fc = gap_and_go.force_close_time(day, close)
    day_rth = gap_and_go.rth_bars(bars, day, close)
    stop = ema_trail_stop(a)
    if stop is None:                              # fail closed: no EMA-trail stop without a low of day
        return {k: a.get(k) for k in ("date", "symbol", "alert_time", "n_today", "over_daily_cap")} | {
            "signal_price": a.get("price"), "rule_set": C.EMA_TRAIL_SET, "status": "no_ema_trail_stop (no lod)"}
    shares = a.get("ema_shares")
    if shares is None:
        shares = gap_and_go.size_shares(float(a["price"]), stop)
    row = {k: a.get(k) for k in ("date", "symbol", "alert_time", "n_today", "over_daily_cap",
                                 "gap_pct", "rvol", "vwap", "vwap_pct", "pm_high", "lod")}
    row.update(stop=round(stop, 4), shares=shares, signal_price=a["price"], news=" | ".join(a.get("news", [])),
               info=" | ".join(a.get("info", [])), rule_set=C.EMA_TRAIL_SET)
    row["ema_warmup_sessions"] = len({d for d in bars.index.date
                                      if d < day and len(gap_and_go.rth_bars(bars, d, session_close(d)))})
    idx = gap_and_go.entry_index_after_signal(day_rth, a["signal_bar"])
    if idx is None:
        row["status"] = "no_entry_bar"
        return row
    ema = gap_and_go.ema_line(bars, day, close)
    kw = dict(force_close=fc, slippage_pct=C.SLIPPAGE_PCT_PER_SIDE, commission_per_share=C.COMMISSION_PER_SHARE)
    pm = gap_and_go.simulate_exits(day_rth, idx, stop, mode=C.EMA_TRAIL_EXIT_MODE, ema=ema, **kw)
    if pm["status"] != "ok":
        row["status"] = pm["status"]
        return row
    base = gap_and_go.simulate_exits(day_rth, idx, stop, mode="baseline", **kw)
    seed = zlib.crc32(f"{a['date']}|{a['symbol']}".encode())
    pmh = a.get("pm_high")
    rnd = gap_and_go.random_entry_control(day_rth, day, n=draws, seed=seed, close=close, mode=C.EMA_TRAIL_EXIT_MODE,
                                   slippage_pct=C.SLIPPAGE_PCT_PER_SIDE, pmh=None if pmh is None else float(pmh),
                                   ema=ema)
    row.update(entry_time=pm["entry_time"], entry=round(pm["entry"], 4), R=round(pm["R"], 4),
               r_net=round(pm["r_multiple"], 3), r_gross=round(pm["gross_r"], 3),
               exits="; ".join(f"{e['time']} {e['reason']} {e['fraction']:.2f}@{e['fill']:.2f}" for e in pm["exits"]),
               ambiguous=pm["ambiguous"], exit_time=pm["exits"][-1]["time"], r_baseline_net=round(base["r_multiple"], 3),
               r_random_mean=round(sum(rnd) / len(rnd), 3) if rnd else None, random_n=len(rnd),
               mfe_r=round(pm["mfe_r"], 2), mae_r=round(pm["mae_r"], 2), status="ok")
    return row


def _set_part(ok: list) -> tuple:
    tot = sum(r["r_net"] for r in ok)
    rnd = [r["r_random_mean"] for r in ok if r.get("r_random_mean") is not None]
    return tot, sum(r["r_baseline_net"] for r in ok), (sum(rnd) / len(rnd) if rnd else None)


def summary_line(day: dt.date, rows: list) -> str:
    """One line, both exit sets always shown, e.g.
    "EOD d: 2 scored, swing-trail +0.10R net (avg +0.05R) · EMA-trail -0.04R net (avg -0.02R);
    baseline +0.10R / EMA-trail -0.03R; random entries avg +0.21R / EMA-trail +0.07R.
    AAA +0.15R / +0.02R, BBB -0.05R / -0.06R (swing-trail / EMA-trail)". A set with nothing to score
    says so ("none scorable (statuses)", or "none scored" when it has no rows). An EMA-trail row
    whose EMA had no prior session to warm up on is flagged at the end ."""
    if not rows:
        return f"EOD {day}: no gap and go alerts today."
    sets = {rs: [r for r in rows if rule_set_of(r) == rs] for rs in RULE_SETS}
    oks = {rs: [r for r in v if r.get("status") == "ok"] for rs, v in sets.items()}
    parts = {rs: _set_part(oks[rs]) if oks[rs] else None for rs in RULE_SETS}
    rj, pm = C.SWING_TRAIL_SET, C.EMA_TRAIL_SET
    n_alerts = max(len(v) for v in sets.values())

    def head(rs):
        if not sets[rs]:
            return f"{rs} none scored"
        if not oks[rs]:
            return f"{rs} none scorable ({', '.join(str(r.get('status')) for r in sets[rs])})"
        return f"{rs} {parts[rs][0]:+.2f}R net (avg {parts[rs][0] / len(oks[rs]):+.2f}R)"

    def pair(i, label):
        vals = [(rs, parts[rs][i]) for rs in RULE_SETS if parts[rs] and parts[rs][i] is not None]
        if not vals:
            return ""
        return f"; {label} " + " / ".join(f"{v:+.2f}R" if rs == rj else f"{rs} {v:+.2f}R" for rs, v in vals)

    s = (f"EOD {day}: {len(oks[rj])} scored" if oks[rj] else f"EOD {day}: {n_alerts} alerts") + ", "
    s += head(rj) + " · " + head(pm)
    s += pair(1, "baseline") + pair(2, "random entries avg")
    by = {rs: {r["symbol"]: r["r_net"] for r in oks[rs]} for rs in RULE_SETS}
    syms = list(dict.fromkeys(r["symbol"] for rs in RULE_SETS for r in sets[rs]))
    fmt = lambda v: "n/a" if v is None else f"{v:+.2f}R"
    s += ". " + ", ".join(f"{x} {fmt(by[rj].get(x))} / {fmt(by[pm].get(x))}" for x in syms) + f" ({rj} / {pm})"
    capped = [rs for rs in RULE_SETS if any(r.get("over_daily_cap") for r in oks[rs])]
    if capped:
        s += f". First {C.MAX_TRADES_PER_DAY} only: " + " / ".join(
            f"{sum(r['r_net'] for r in oks[rs] if not r.get('over_daily_cap')):+.2f}R" for rs in RULE_SETS if oks[rs])
    cold = [r["symbol"] for r in oks[pm] if str(r.get("ema_warmup_sessions")) in ("0", "")]
    if cold:
        s += f". ⚠ {pm} 21-EMA not warmed (0 prior sessions): {', '.join(cold)}"
    return s


def eod_block(day: dt.date, rows: list) -> str:
    """Phone layout of the day's result: one line per alert, swing-trail exits first, then the
    totals. HTML; summary_line stays the one-line log / CSV form."""
    if not rows:
        return "No gap and go alerts today."
    e = notify.esc
    rj, pm = C.SWING_TRAIL_SET, C.EMA_TRAIL_SET
    sets = {rs: [r for r in rows if rule_set_of(r) == rs] for rs in RULE_SETS}
    oks = {rs: [r for r in v if r.get("status") == "ok"] for rs, v in sets.items()}
    by = {rs: {r["symbol"]: r for r in sets[rs]} for rs in RULE_SETS}
    fmt = lambda r: ("n/a" if r is None else f"{r['r_net']:+.2f}R" if r.get("status") == "ok"
                     else e(str(r.get("status"))))
    out = []
    for x in dict.fromkeys(r["symbol"] for rs in RULE_SETS for r in sets[rs]):
        a, b = by[rj].get(x), by[pm].get(x)
        v = a["r_net"] if a and a.get("status") == "ok" else None
        icon = "➖" if v is None or v == 0 else ("✅" if v > 0 else "❌")
        out.append(f"{icon} <b>{e(x)}</b>  swing-trail {fmt(a)}  ·  EMA-trail {fmt(b)}")

    def tot(rs):
        if not oks[rs]:
            return "none scored"
        t = sum(r["r_net"] for r in oks[rs])
        return f"{t:+.2f}R (avg {t / len(oks[rs]):+.2f}R)"
    out += ["", f"<b>Total</b>  swing-trail {tot(rj)}", f"<b>Total</b>  EMA-trail {tot(pm)}"]
    if oks[rj]:
        _, base, rnd = _set_part(oks[rj])
        out.append(f"<i>Same names: baseline exits {base:+.2f}R"
                   + (f"  ·  random entries avg {rnd:+.2f}R" if rnd is not None else "") + "</i>")
    capped = lambda r: r.get("over_daily_cap") in (True, "True", "true", "1")   # bool live, text from the CSV
    if any(capped(r) for rs in RULE_SETS for r in oks[rs]):
        out.append(f"First {C.MAX_TRADES_PER_DAY} only: swing-trail / EMA-trail " + " / ".join(
            f"{sum(r['r_net'] for r in oks[rs] if not capped(r)):+.2f}R" for rs in RULE_SETS if oks[rs]))
    cold = [r["symbol"] for r in oks[pm] if str(r.get("ema_warmup_sessions")) in ("0", "")]
    if cold:
        out.append(f"⚠️ EMA-trail 21-EMA not warmed up: {e(', '.join(cold))}")
    return "\n".join(out)


def max_drawdown(rs: list) -> float:
    peak = cum = dd = 0.0
    for r in rs:
        cum += r
        peak = max(peak, cum)
        dd = max(dd, peak - cum)
    return dd


_SET_DEFAULT = object()


def kill_check(rows: list, worst_bt_dd=_SET_DEFAULT, rule_set: str = C.SWING_TRAIL_SET):
    """RULES.md §10, for one exit set (rows of other sets are ignored; no rule_set = swing-trail).
    rows: scored alerts in exit order. Returns a report line, or None if < 30 of that set.
    worst_bt_dd defaults to that set's own backtest worst drawdown (config.BACKTEST_WORST_DD_BY_SET);
    None = not set."""
    if worst_bt_dd is _SET_DEFAULT:
        worst_bt_dd = C.BACKTEST_WORST_DD_BY_SET.get(rule_set)
    ok = [r for r in rows if r.get("status") == "ok" and r.get("r_net") not in (None, "")
          and rule_set_of(r) == rule_set]
    ok.sort(key=lambda r: (str(r.get("date", "")), str(r.get("exit_time", ""))))   # RULES.md §6.4: exit order
    if len(ok) < C.KILL_MIN_SCORED:
        return None
    last = ok[-C.KILL_MIN_SCORED:]
    avg = sum(float(r["r_net"]) for r in last) / len(last)
    rnd = [float(r["r_random_mean"]) for r in last if r.get("r_random_mean") not in (None, "")]
    ravg = sum(rnd) / len(rnd) if rnd else None
    dd = max_drawdown([float(r["r_net"]) for r in ok])
    trips = []
    if ravg is not None and avg < ravg:
        trips.append(f"last {len(last)} avg {avg:+.2f}R < random {ravg:+.2f}R")
    if worst_bt_dd is not None and dd > worst_bt_dd:
        trips.append(f"drawdown {dd:.1f}R > worst backtest {worst_bt_dd:.1f}R")
    head = "KILL RULE TRIPPED: " + "; ".join(trips) if trips else "kill rules OK"
    bt = f"{worst_bt_dd:.1f}R" if worst_bt_dd is not None else "not set (config.BACKTEST_WORST_DD_BY_SET)"
    return (f"{head}. Last {len(last)}: avg {avg:+.2f}R vs random "
            f"{'n/a' if ravg is None else f'{ravg:+.2f}R'}; drawdown {dd:.1f}R, backtest worst {bt}")


def _migrate_header(path) -> None:
    """A file written with an older FIELDS list (no rule_set column) is rewritten once with the
    current header, every old value kept and new columns blank (blank rule_set = swing-trail), so
    appended rows never land under the wrong column. tmp + replace."""
    with open(path, newline="") as f:
        r = csv.reader(f)
        head = next(r, None)
    if head is None or head == FIELDS:
        return
    with open(path, newline="") as f:
        old = list(csv.DictReader(f))
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS + [h for h in head if h not in FIELDS], extrasaction="ignore")
        w.writeheader()
        for row in old:
            w.writerow(row)
    tmp.replace(path)


def append_csv(rows: list, path=None):
    path = path or C.out_path("alerts.csv")      # data/dryrun/alerts.csv under --dry-run
    new = not path.exists()
    if not new:
        _migrate_header(path)
    with open(path, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
        if new:
            w.writeheader()
        for r in rows:
            w.writerow(r)


def read_csv(path=None) -> list:
    path = path or C.out_path("alerts.csv")      # data/dryrun/alerts.csv under --dry-run
    if not path.exists():
        return []
    with open(path) as f:
        rows = list(csv.DictReader(f))
    for r in rows:                                # back-compat: no rule_set = the swing-trail set
        r["rule_set"] = rule_set_of(r)
    return rows


def score_day(day: dt.date, alerts: list, fetch) -> list:
    """fetch(symbol, start, end) -> 5-min bars, from EMA_TRAIL_EMA_WARMUP_CALENDAR_DAYS before the
    day (the EMA-trail 21-EMA warm-up; swing-trail reads only the day's regular hours). Returns the
    scored rows: every alert's swing-trail row first, then every alert's EMA-trail row. A failed
    fetch gives "data_error" in both sets; an error inside one set's scoring gives "data_error" in
    that set only; the other alerts are still scored."""
    rj, pm = [], []
    close = session_close(day)
    start = at(day, "09:30") - dt.timedelta(days=C.EMA_TRAIL_EMA_WARMUP_CALENDAR_DAYS)
    for a in alerts:
        base = {k: a.get(k) for k in ("date", "symbol", "alert_time", "n_today", "over_daily_cap", "gap_pct", "rvol")}

        def err(e, rs, stop, shares):
            return dict(base, stop=stop, shares=shares, rule_set=rs, signal_price=a.get("price"),
                        status=f"data_error ({type(e).__name__})")
        try:
            b = fetch(a["symbol"], start, at(day, close))
        except Exception as e:                    # no bars: both sets fail
            rj.append(err(e, C.SWING_TRAIL_SET, a.get("stop"), a.get("shares")))
            pm.append(err(e, C.EMA_TRAIL_SET, a.get("ema_stop"), a.get("ema_shares")))
            continue
        try:                                      # each set in its own try:
            rj.append(score_alert(a, gap_and_go.rth_bars(b, day, close)))   # an EMA-trail error never voids swing-trail
        except Exception as e:
            rj.append(err(e, C.SWING_TRAIL_SET, a.get("stop"), a.get("shares")))
        try:
            pm.append(score_alert_ema(a, b))
        except Exception as e:
            pm.append(err(e, C.EMA_TRAIL_SET, a.get("ema_stop"), a.get("ema_shares")))
    return rj + pm


def run_live(now: dt.datetime, state: dict, log) -> str:
    import schwab_data as S
    day = now.date()
    rows = score_day(day, state.get("alerts", []), S.intraday)
    append_csv(rows)
    line = summary_line(day, rows)
    state["scored"] = now.isoformat()
    state["eod_line"] = line                         # one-line form, for the run log
    state["eod_block"] = eod_block(day, rows)       # sent once, inside run.py's daily "scanner ran" message
    errs = sorted({r["symbol"] for r in rows if str(r.get("status", "")).startswith("data_error")})
    if errs:
        import health
        health.failed(state, "score_eod data", f"{len(errs)} alerts not scored: " + ", ".join(errs), now,
                      key="score_eod|data|" + ",".join(sorted(errs)))
    if is_last_trading_day_of_week(day):          # holiday Fridays still get the weekly check
        hist = read_csv()
        for rs in RULE_SETS:                      # kill rules per exit set
            k = kill_check(hist, rule_set=rs)
            if k:
                kill = k.startswith("KILL")
                notify.send(("🛑 " if kill else "⚠️ ") + f"<b>Kill rules · {rs}</b>\n" + notify.esc(k),
                            f"Gap and go kill rules {rs}")
    return f"score_eod {len(rows)} rows"
