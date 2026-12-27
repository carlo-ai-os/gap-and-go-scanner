"""macOS only: keeps the scanner's launchd timer on ET trading hours, wherever the Mac's clock is set.

The scanner job (com.example.gap-scanner) fires only on the 5-minute marks where run.py can have work, Mon-Fri ET:
  07:00-09:25  universe refresh (07:00+) and scanner A (08:00-09:29)
  10:05-15:30  scanner B (last closed bar inside 10:05-15:30); also covers early-close scoring from 13:30
  16:30-19:55  score_eod (16:30, retried until 20:00)
launchd only knows the Mac's local clock, so this script converts those ET marks to local weekday/hour/minute
for the coming week (with ET and local daylight saving) and writes the job to ~/Library/LaunchAgents, from the
template in launchd/, when they change.
NYSE holidays still fire; run.py exits at once on them.

It runs from its own small job, com.example.gap-scanner-schedule: at login, whenever /private/etc changes (a
time-zone switch replaces the /etc/localtime symlink, and watching the symlink itself does not fire), and every
hour as a fallback (also catches the ET daylight-saving switch).

  python3 schedule.py            write + reload the scanner job only if its schedule changed
  python3 schedule.py --print    show the local schedule it would write, change nothing
  python3 schedule.py --tz Europe/London --print   same, as if the Mac were in that zone
"""
from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import os
import plistlib
import subprocess
import sys
import time
from pathlib import Path
from xml.sax.saxutils import escape
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
ET = ZoneInfo("America/New_York")
LABEL = "com.example.gap-scanner"
TEMPLATE = HERE / "launchd" / f"{LABEL}.plist"
LIVE_PLIST = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
RUN_LOCK = HERE / "logs" / "run.lock"
LOG = HERE / "logs" / "schedule.log"

# ET windows, [start, end] inclusive, on 5-minute marks. Keep in step with config.py / run.due_tasks.
WINDOWS = [("07:00", "09:25"), ("10:05", "15:30"), ("16:30", "19:55")]


def et_marks() -> list[dt.time]:
    out = []
    for a, b in WINDOWS:
        t = dt.datetime.strptime(a, "%H:%M")
        end = dt.datetime.strptime(b, "%H:%M")
        while t <= end:
            out.append(t.time())
            t += dt.timedelta(minutes=5)
    return out


def local_tz(name: str | None):
    if name:
        return ZoneInfo(name)
    link = os.path.realpath("/etc/localtime")            # e.g. /var/db/timezone/zoneinfo/Europe/London
    if "zoneinfo/" in link:
        try:
            return ZoneInfo(link.split("zoneinfo/", 1)[1])   # the named zone knows its own daylight saving
        except Exception:
            pass
    return dt.datetime.now().astimezone().tzinfo         # fallback: today's fixed offset (the daily run refreshes it)


def local_slots(tz, today: dt.date | None = None) -> list[tuple[int, int, int]]:
    """(launchd weekday 0=Sun, hour, minute) for every ET mark on the next 7 days' ET weekdays."""
    today = today or dt.datetime.now(ET).date()
    slots = set()
    for i in range(7):
        d = today + dt.timedelta(days=i)
        if d.weekday() >= 5:
            continue
        for t in et_marks():
            loc = dt.datetime.combine(d, t, ET).astimezone(tz)
            slots.add(((loc.weekday() + 1) % 7, loc.hour, loc.minute))
    return sorted(slots)


def load_template(python: str = sys.executable, install_dir: Path = HERE) -> dict:
    """The scanner job template with its two placeholders filled in."""
    text = TEMPLATE.read_text().replace("__PYTHON__", escape(python)).replace("__INSTALL_DIR__", escape(str(install_dir)))
    return plistlib.loads(text.encode())


def build_plist(slots, base: dict) -> dict:
    p = dict(base)
    p["StartCalendarInterval"] = [{"Weekday": w, "Hour": h, "Minute": m} for w, h, m in slots]
    return p


def log(msg: str) -> None:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(LOG, "a") as f:
        f.write(f"{dt.datetime.now():%Y-%m-%d %H:%M:%S %Z} {msg}\n")


def reload_job() -> None:
    uid = os.getuid()
    subprocess.run(["/bin/launchctl", "bootout", f"gui/{uid}/{LABEL}"], capture_output=True)
    for _ in range(10):           # bootout is asynchronous; bootstrap fails while the old job is still going
        r = subprocess.run(["/bin/launchctl", "bootstrap", f"gui/{uid}", str(LIVE_PLIST)], capture_output=True, text=True)
        if r.returncode == 0:
            return
        time.sleep(1)
    raise RuntimeError(f"launchctl bootstrap failed: {r.stderr.strip()}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--print", action="store_true")
    ap.add_argument("--tz")
    a = ap.parse_args(argv)
    tz = local_tz(a.tz)
    slots = local_slots(tz)
    if a.print:
        print(f"local zone {tz}; {len(slots)} runs a week")
        days = "Sun Mon Tue Wed Thu Fri Sat".split()
        for w in range(7):
            mine = [(h, m) for ww, h, m in slots if ww == w]
            if mine:
                print(f"  {days[w]} {mine[0][0]:02d}:{mine[0][1]:02d} to {mine[-1][0]:02d}:{mine[-1][1]:02d} local, {len(mine)} runs")
        return 0

    base = load_template()
    want = build_plist(slots, base)
    have = plistlib.loads(LIVE_PLIST.read_bytes()) if LIVE_PLIST.exists() else None
    if have == want:
        return 0
    data = plistlib.dumps(want)
    LIVE_PLIST.parent.mkdir(parents=True, exist_ok=True)
    LIVE_PLIST.write_bytes(data)
    RUN_LOCK.parent.mkdir(parents=True, exist_ok=True)
    with open(RUN_LOCK, "a+") as lf:     # never cut a scanner run short: wait for it to finish
        fcntl.flock(lf, fcntl.LOCK_EX)
        reload_job()
    log(f"schedule rewritten for {tz}: {len(slots)} runs a week")
    return 0


if __name__ == "__main__":
    sys.exit(main())
