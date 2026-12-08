"""Daily copy of what exists only in the website's data folder, so a failed disk or a bad deploy cannot lose it.

Everything else there (the database) is rebuilt by the pipeline. Only these are written by the site itself: the
emergency waits history (er_history.db), and what people send through the site (submissions, 'Suggest an update'
notes, 'Was this right?' answers).

The worker container (refresh.py daily) copies the website's data folder (/publish) to /backup, which
docker-compose maps to /mnt/user/backups/city-resources on the array (appdata lives on the cache SSD, so the copy is
on other disks). Copies are kept 14 days, one folder a day. The privacy notice's deletion schedule is applied to
every copy kept, each day, so a backup never holds contact details longer than the notice promises.

    python -I backup_server.py --from <data folder> --to <backup folder>     the same by hand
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

KEEP_DAYS = 14
FILES = ("submissions.jsonl", "suggestions.jsonl", "feedback.jsonl")


def run(src, dest):
    src, dest = Path(src), Path(dest)
    if not src.exists() or not dest.exists():
        print(f"backup: {src if not src.exists() else dest} is not there; nothing copied", flush=True)
        return 1
    today = dest / dt.date.today().isoformat()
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
    for d in sorted(p for p in dest.iterdir() if p.is_dir()):
        try:
            day = dt.date.fromisoformat(d.name)
        except ValueError:
            continue
        if day < cutoff:
            shutil.rmtree(d)
            removed += 1
        else:
            RS.purge(folder=d)
    print(f"backup: {', '.join(copied) or 'nothing to copy'} -> {today}; {removed} copies older than {KEEP_DAYS} days removed",
          flush=True)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--from", dest="src", required=True)
    ap.add_argument("--to", dest="dest", required=True)
    a = ap.parse_args(argv)
    return run(a.src, a.dest)


if __name__ == "__main__":
    sys.exit(main())
