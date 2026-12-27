"""Single entry point. launchd runs it on the 5-minute marks of the ET work windows (schedule.py); it decides what is due (ET clock).

  python3 run.py                         live: run whatever is due now
  python3 run.py --dry-run               live data, print messages instead of sending
  python3 run.py --at "2026-10-26 10:35" replay that ET moment from Schwab bars (prints only)
  python3 run.py --task scanner_a        force one task now (universe|scanner_a|scanner_b|score_eod)
  python3 run.py --test-telegram         send one test message

Schedule (ET, trading days only; weekends and NYSE holidays exit at once):
  07:00+     universe.py when data/universe.csv is older than 6 days (or missing)
  08:00-9:29 scanner A every run; 9:00 list, 9:25 final list
  10:05-15:30 (last closed bar end) scanner B every run
  16:30-20:00 score_eod once, then the daily "scanner ran" line
Every working run: token-age check (warn from day 5, pause at day 7), one line in logs/run.log (closed and idle runs exit silently),
a FAILED alert on any error. A lock file stops overlapping runs.
"""
from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import json
import os
import sys
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import config as C  # noqa: E402
import health  # noqa: E402
import market_calendar as M  # noqa: E402
import notify  # noqa: E402

LOCK = C.LOGS / "run.lock"              # live runs
SIDE_LOCK = C.LOGS / "run_side.lock"    # --dry-run / --at: never block a live run
LOCK_SKIPS = C.LOGS / "lock_skips"
CAL_STAMP = C.LOGS / "calendar_missing.stamp"
RUNLOG = C.LOGS / "run.log"


def log_line(text: str) -> None:
    C.LOGS.mkdir(parents=True, exist_ok=True)
    with open(RUNLOG, "a") as f:
        f.write(text.replace("\n", " ") + "\n")


def state_path(day: dt.date, dry: bool) -> Path:
    """data/state_<day>.json live; data/dryrun/state_<day>.json under --dry-run."""
    return C.out_path(f"state_{day.isoformat()}.json")


def load_state(day, dry) -> dict:
    p = state_path(day, dry)
    try:
        return json.loads(p.read_text()) if p.exists() else {}
    except ValueError:
        return {}


def save_state(day, dry, state) -> None:
    p = state_path(day, dry)
    C.DATA.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1, default=str))
    tmp.replace(p)


def due_tasks(now: dt.datetime, state: dict, universe_age: float) -> list:
    """Pure: which tasks are due at `now` (ET) on a trading day."""
    day, t = now.date(), now.time()
    close = M.session_close(day)
    tasks = []
    if (universe_age > C.UNIVERSE_MAX_AGE_DAYS and t >= M.hm(C.UNIVERSE_REFRESH_FROM) and t < close
            and not state.get("universe_failed")):      # after a refused rebuild, retry next day
        tasks.append("universe")
    if M.hm(C.SCANNER_A_START) <= t < M.hm(C.SCANNER_A_END):
        tasks.append("scanner_a")
    import scanner_b
    if scanner_b.in_window(now):
        tasks.append("scanner_b")
    score_from = M.shift(close, 30) if close != M.REGULAR_CLOSE else M.hm(C.SCORE_EOD_AT)
    if score_from <= t < M.hm(C.SCORE_EOD_UNTIL) and not state.get("scored"):
        tasks.append("score_eod")
    return tasks


def run_task(name: str, now, state) -> str:
    if name == "universe":
        import universe
        try:
            n = len(universe.build(dry_run=C.DRY, log=log_line))
            return f"universe {n} names; {universe.LAST_SUMMARY}"
        except universe.UniverseShrink:
            state["universe_failed"] = now.isoformat()   # keep last week's file; next trading day retries
            raise
    if name == "scanner_a":
        import scanner_a
        return scanner_a.run_live(now, state, log_line)
    if name == "scanner_b":
        import scanner_b
        return scanner_b.run_live(now, state, log_line)
    if name == "score_eod":
        import score_eod
        out = score_eod.run_live(now, state, log_line)
        notify.send(health.daily_line(now.date(), state.get("n_checked", 0), state.get("n_gappers", 0),
                                      len(state.get("alerts", [])),
                                      state.get("eod_block") or notify.esc(state.get("eod_line", ""))), "Gap scanner")
        # one message a day: score_eod hands its result over instead of sending it
        return out
    raise ValueError(name)


def token_gate(state, now, day_key) -> bool:
    """True when Schwab may be called. Sends the warning / lapse message once a day."""
    import schwab_data as S
    age = health.token_age_days(S.token_path())
    msg = health.token_warning(age)
    if msg and state.get("token_msg_day") != day_key:
        notify.send(("🔴 <b>FAILED</b> · " if health.token_lapsed(age) else "🔑 ") + notify.esc(msg), "Schwab login")
        state["token_msg_day"] = day_key
    if age is None:
        health.failed(state, "token", "Schwab token.json missing or unreadable", now)
    return not health.token_lapsed(age)


def live(args) -> int:
    t0 = time.time()
    now = M.now_et()
    day = now.date()
    try:
        if not M.is_trading_day(day):
            return 0                                # no log line when closed or idle, to keep the log readable
    except M.CalendarMissing as e:
        today = day.isoformat()                     # once a day, not every 5 minutes
        if not (CAL_STAMP.exists() and CAL_STAMP.read_text().strip() == today):
            notify.send(health.failed_text("calendar", str(e)), "Gap scanner FAILED")
            CAL_STAMP.write_text(today)
        log_line(f"{now:%Y-%m-%d %H:%M} ET | FAILED calendar: {e}")
        return 2
    state = load_state(day, args.dry_run)
    import universe
    tasks = [args.task] if args.task else due_tasks(now, state, universe.age_days())
    if not tasks:
        save_state(day, args.dry_run, state)
        return 0
    if not token_gate(state, now, day.isoformat()):
        if "scanner_a" in tasks:                    # scanner B reads this and sends one plain note
            state["scanner_a_skipped"] = "token"
        save_state(day, args.dry_run, state)
        log_line(f"{now:%Y-%m-%d %H:%M} ET | {','.join(tasks)} | SKIPPED Schwab token lapsed or missing")
        return 2
    if "scanner_b" in tasks and not args.task:
        since = (now.minute % C.BAR_MINUTES) * 60 + now.second
        if since < C.BAR_SETTLE_SECONDS:
            time.sleep(C.BAR_SETTLE_SECONDS - since)
            now = M.now_et()
    notes, rc = [], 0
    for task in tasks:
        try:
            notes.append(run_task(task, now, state))
        except Exception as e:
            rc = 1
            reason = f"{type(e).__name__}: {str(e)[:200]}"
            notes.append(f"{task} FAILED {reason}")
            health.failed(state, task, reason, now, key=f"{task}|{type(e).__name__}")
            with open(C.LOGS / "errors.log", "a") as f:
                f.write(f"--- {now.isoformat()} {task}\n{traceback.format_exc()}\n")
        save_state(day, args.dry_run, state)
    log_line(f"{now:%Y-%m-%d %H:%M} ET | {','.join(tasks)} | {'ok' if rc == 0 else 'FAILED'} | "
             f"{time.time() - t0:.1f}s | " + " ; ".join(notes))
    return rc


def replay(args) -> int:
    """--at: replay one past ET moment from Schwab bars. Prints; sends nothing; writes no live state."""
    import econ_calendar
    import scanner_a
    import scanner_b
    import schwab_data as S
    import score_eod
    import gap_and_go
    notify.DRY_RUN = True
    T = dt.datetime.strptime(args.at.replace(" ET", ""), "%Y-%m-%d %H:%M").replace(tzinfo=M.ET)
    day = T.date()
    if not M.is_trading_day(day):
        print(f"{day} is not a trading day")
        return 0
    say = print
    if T.time() < M.hm(C.SCANNER_A_START):
        say("before 08:00 ET: nothing would have run")
        return 0
    bars = {}
    pm_upto = min(T, M.at(day, C.LIST_FINAL_AT))
    gappers, n = scanner_a.replay(day, pm_upto, say, bars)
    if T >= M.at(day, C.LIST_FIRST_AT):
        first, _ = scanner_a.replay(day, M.at(day, C.LIST_FIRST_AT), lambda *_: None, bars)
        notify.send(scanner_a.list_text(first, day, C.LIST_FIRST_AT, n))
    if T >= M.at(day, C.LIST_FINAL_AT):
        notify.send(scanner_a.list_text(gappers, day, C.LIST_FINAL_AT + " final", n))
    else:
        say(scanner_a.list_text(gappers, day, f"{T:%H:%M} (in progress)", n))
    syms = [g["schwab_symbol"] for g in gappers]
    daily = {s: S.daily_cached(s, M.now_et().date()) for s in syms}
    events, note = econ_calendar.all_events()
    weeks = econ_calendar.covered_weeks()
    if not econ_calendar.covers(day, events, weeks):
        say(f"news tag: calendar does not cover the week of {day} ({note}); alerts say 'news check unavailable'")
    alerts, last_evals = [], {}
    close = M.session_close(day)
    earliest, latest = gap_and_go.entry_window(day, close)
    m = M.at(day, earliest)
    while m <= min(T, M.at(day, latest)):
        new, evals = scanner_b.check(day, m, syms, bars, daily, {a["symbol"] for a in alerts}, len(alerts),
                                     events, weeks)
        last_evals.update(evals)
        for a in new:
            notify.send(scanner_b.alert_text(a))
        alerts += new
        m += gap_and_go.BAR
    if T >= M.at(day, earliest):
        say(f"\nGap and go check {earliest:%H:%M}-{min(T, M.at(day, latest)):%H:%M} ET on {len(syms)} gappers: "
            f"{len(alerts)} alerts")
        for s in syms:
            ev = last_evals.get(s, {})
            fl = ev.get("filters", {})
            mark = " ".join(f"{k}{'✓' if v else '✗'}" for k, v in fl.items()) or "; ".join(ev.get("reasons", []))
            fault = f"  DATA FAULT: {ev['data_fault']}" if ev.get("data_fault") else ""
            say(f"  {s:6s} last check {ev.get('signal_end', '-')}: {mark}{fault}")
    if T >= M.at(day, M.shift(close, 30)) and alerts:
        rows = score_eod.score_day(day, alerts, lambda s, a, b: bars[s] if s in bars   # 30 days: 21-EMA warm-up
                                   else S.intraday(s, a, b))
        notify.send(score_eod.eod_block(day, rows))
        out = C.DATA / "replay"
        out.mkdir(parents=True, exist_ok=True)
        dest = out / f"alerts_replay_{day}.csv"
        dest.unlink(missing_ok=True)                  # a replay rewrites its file, never appends
        score_eod.append_csv(rows, dest)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--at", help='ET moment to replay, "YYYY-MM-DD HH:MM"')
    ap.add_argument("--task", choices=["universe", "scanner_a", "scanner_b", "score_eod"])
    ap.add_argument("--test-telegram", action="store_true")
    args = ap.parse_args()
    C.LOGS.mkdir(parents=True, exist_ok=True)
    notify.set_logger(lambda s: log_line(f"{M.now_et():%Y-%m-%d %H:%M} ET | {s}"))
    if args.dry_run or args.at:
        notify.DRY_RUN = True
        C.DRY = True                                # live files are never written
    if args.test_telegram:
        ok = notify.send("Gap scanner test message: Telegram is set up.", "Gap scanner")
        print("sent" if ok else "not sent (see logs/run.log)")
        return 0 if ok else 1
    side = bool(args.dry_run or args.at)
    lockf = open(SIDE_LOCK if side else LOCK, "a+")   # "a+": a skipped run never truncates the holder's pid
    try:
        fcntl.flock(lockf, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lockf.close()
        print("locked by another run")
        log_line(f"{M.now_et():%Y-%m-%d %H:%M} ET | skipped: locked by another {'side' if side else 'live'} run")
        if not side:
            n = (int(LOCK_SKIPS.read_text() or 0) if LOCK_SKIPS.exists() else 0) + 1
            LOCK_SKIPS.write_text(str(n))
            if n % 12 == 2:                             # at the 2nd skip, then hourly
                notify.send(health.failed_text("run.py", "two runs in a row skipped, a previous run still "
                                               "holds the lock (stuck?)"), "Gap scanner FAILED")
        return 3
    if not side and LOCK_SKIPS.exists():
        LOCK_SKIPS.unlink()
    lockf.seek(0)
    lockf.truncate()
    lockf.write(str(os.getpid()))
    lockf.flush()
    try:
        return replay(args) if args.at else live(args)
    except Exception as e:  # last-resort guard: make silence impossible
        reason = f"{type(e).__name__}: {str(e)[:200]}"
        if not (args.at or args.dry_run):
            notify.send(health.failed_text("run.py", reason), "Gap scanner FAILED")
        log_line(f"{M.now_et():%Y-%m-%d %H:%M} ET | FAILED run.py {reason}")
        with open(C.LOGS / "errors.log", "a") as f:
            f.write(f"--- {M.now_et().isoformat()} run.py\n{traceback.format_exc()}\n")
        if args.at:
            raise
        return 1
    finally:
        fcntl.flock(lockf, fcntl.LOCK_UN)
        lockf.close()


if __name__ == "__main__":
    sys.exit(main())
