"""Is everything running? Prints one line per problem (nothing when all is well). Run in the worker container by
deploy/health_check.sh every 30 minutes, which sends an Unraid notification when a problem appears.

    docker exec city-resources-worker python -I health.py

Checks:
  - the last daily, weekly and monthly runs finished without a failed step (data/refresh_status.json);
  - the daily run happened in the last 30 hours, the weekly in the last 8 days, the monthly in the last 32 days;
  - the website has a database built in the last 30 hours;
  - the emergency waits were recorded in the last hour (the website reads them every 15 minutes);
  - a backup was made in the last 2 days;
  - the City's shelter occupancy (published every day) is no more than 4 days old.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PUBLISH = Path(os.environ.get("PUBLISH_DIR", "/publish"))
BACKUP = Path(os.environ.get("BACKUP_DIR", "/backup"))
MAX_AGE = {"daily": dt.timedelta(hours=30), "weekly": dt.timedelta(days=8), "monthly": dt.timedelta(days=32)}


def problems(now=None):
    now = now or dt.datetime.now()
    out = []
    status_file = ROOT / "data" / "refresh_status.json"
    status = json.loads(status_file.read_text()) if status_file.exists() else {}
    state_file = ROOT / "data" / "scheduler_state.json"
    state = json.loads(state_file.read_text()) if state_file.exists() else {}
    for kind, age in MAX_AGE.items():
        s = status.get(kind) or {}
        if s.get("failed"):
            out.append(f"The last {kind} refresh ({s.get('finished', '?')[:16]}) had failures: " + "; ".join(s["failed"])[:400])
        last = state.get(kind)
        if last and now - dt.datetime.fromisoformat(last) > age:
            out.append(f"The {kind} refresh has not run since {last[:16]}: is the worker's scheduler running?")
    db = PUBLISH / "city_resources.db"
    try:
        with sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=30) as c:
            built = dict(c.execute("select key, value from meta").fetchall()).get("built_at")
            if not built or now - dt.datetime.fromisoformat(built) > dt.timedelta(hours=30):
                out.append(f"The website's database was built {built or 'at an unknown time'}: over 30 hours ago.")
            day = c.execute("select max(occupancy_date) from raw_tor_shelter_occupancy").fetchone()[0]
            if day and (now.date() - dt.date.fromisoformat(str(day)[:10])).days > 4:
                out.append(f"The City's shelter occupancy is from {str(day)[:10]}: the daily feed may have stopped.")
    except sqlite3.Error as e:
        out.append(f"The website's database cannot be read: {e}")
    hist = PUBLISH / "er_history.db"
    try:
        with sqlite3.connect(f"file:{hist}?mode=ro", uri=True, timeout=30) as c:
            last = c.execute("select max(at) from waits").fetchone()[0]  # UTC
        if not last or dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(last).replace(tzinfo=dt.timezone.utc) > dt.timedelta(hours=1):
            out.append(f"Emergency waits were last recorded {last or 'never'} (UTC): the website's wait reader may have stopped.")
    except sqlite3.Error as e:
        out.append(f"The emergency waits history cannot be read: {e}")
    days = sorted(p.name for p in BACKUP.iterdir() if p.is_dir()) if BACKUP.exists() else []
    if not days or (now.date() - dt.date.fromisoformat(days[-1])).days > 2:
        out.append(f"The last backup is from {days[-1] if days else 'never'}.")
    return out


if __name__ == "__main__":
    for p in problems():
        print(p)
