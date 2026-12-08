"""Nightly copy of what exists only on the server, so a failed disk or a bad deploy cannot lose it.

Everything else on the server (the database, the website code) is rebuilt from this PC. Only these are written
there: the emergency waits history (er_history.db), and what people send through the site (submissions,
'Suggest an update' notes, 'Was this right?' answers).

Copies go to data/server_backup/<date>/ and are kept 14 days. The privacy notice's deletion schedule is applied to
every copy kept, each night, so a backup never holds contact details longer than the notice promises.

    python -I backup_server.py                    copy from Z:\\appdata\\city-resources\\data
    python -I backup_server.py --from <folder>    copy from another folder
"""
from __future__ import annotations

import argparse
import datetime as dt
import shutil
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import review_submissions as RS  # noqa: E402

SERVER = Path(r"Z:\appdata\city-resources\data")
DEST = ROOT / "data" / "server_backup"
KEEP_DAYS = 14
FILES = ("submissions.jsonl", "suggestions.jsonl", "feedback.jsonl")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--from", dest="src", default=str(SERVER))
    a = ap.parse_args(argv)
    src = Path(a.src)
    if not src.exists():
        print(f"backup: {src} is not reachable; nothing copied")
        return 1
    today = DEST / dt.date.today().isoformat()
    today.mkdir(parents=True, exist_ok=True)
    copied = []
    hist = src / "er_history.db"
    if hist.exists():  # the site writes to it every 15 minutes: copy it with SQLite's own backup, not as a file
        with sqlite3.connect(f"file:{hist}?mode=ro", uri=True, timeout=60) as s, sqlite3.connect(today / "er_history.db") as d:
            s.backup(d)
        copied.append("er_history.db")
    for name in FILES:
        if (src / name).exists():
            shutil.copy2(src / name, today / name)
            copied.append(name)
    # keep 14 days; every copy kept follows the deletion schedule
    cutoff = dt.date.today() - dt.timedelta(days=KEEP_DAYS)
    removed = 0
    for d in sorted(p for p in DEST.iterdir() if p.is_dir()):
        try:
            day = dt.date.fromisoformat(d.name)
        except ValueError:
            continue
        if day < cutoff:
            shutil.rmtree(d)
            removed += 1
        else:
            RS.purge(folder=d)
    print(f"backup: {', '.join(copied) or 'nothing to copy'} -> {today}; {removed} copies older than {KEEP_DAYS} days removed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
