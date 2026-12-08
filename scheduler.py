"""When the worker container runs refresh.py (Toronto time, TZ=America/Toronto):

    daily     every day at 07:30
    weekly    Sundays at 03:00
    monthly   the 1st of the month at 04:00

One run at a time; a run that was due while the container was down starts when it comes back (the last run of each
kind is kept in data/scheduler_state.json). Nothing here needs a PC.
"""
from __future__ import annotations

import datetime as dt
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STATE = ROOT / "data" / "scheduler_state.json"


def last_due(kind, now):
    """the most recent moment this kind of run was due"""
    if kind == "daily":
        t = now.replace(hour=7, minute=30, second=0, microsecond=0)
        return t if t <= now else t - dt.timedelta(days=1)
    if kind == "weekly":
        t = (now - dt.timedelta(days=(now.weekday() - 6) % 7)).replace(hour=3, minute=0, second=0, microsecond=0)
        return t if t <= now else t - dt.timedelta(days=7)
    t = now.replace(day=1, hour=4, minute=0, second=0, microsecond=0)
    if t > now:
        prev = (t - dt.timedelta(days=1)).replace(day=1)
        t = prev
    return t


def main():
    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    if not state:  # first start: nothing is overdue yet
        now = dt.datetime.now()
        state = {k: now.isoformat(timespec="seconds") for k in ("daily", "weekly", "monthly")}
        STATE.write_text(json.dumps(state, indent=1))
    print(f"scheduler started; last runs {state}", flush=True)
    while True:
        now = dt.datetime.now()
        for kind in ("monthly", "weekly", "daily"):  # the biggest first; one run at a time
            if dt.datetime.fromisoformat(state[kind]) < last_due(kind, now):
                print(f"{now:%Y-%m-%d %H:%M} running {kind}", flush=True)
                subprocess.run([sys.executable, "-I", str(ROOT / "refresh.py"), kind], cwd=ROOT)
                state[kind] = dt.datetime.now().isoformat(timespec="seconds")
                STATE.write_text(json.dumps(state, indent=1))
                break
        time.sleep(60)


if __name__ == "__main__":
    main()
