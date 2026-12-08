"""Scheduled refresh for City Resources, run by the worker container on Unraid (scheduler.py).

    python -I refresh.py daily     shelter occupancy (the City publishes it every day), rebuild, publish, back up
    python -I refresh.py weekly    re-collect all sources, merge, read hours, descriptions and intake notes from
                                   agency sites, rebuild, dashboard, publish
    python -I refresh.py monthly   emergency departments, full employer-board crawl, dead-website check, rebuild,
                                   publish; then fetch websites to read (new ones and ones read over 180 days ago)

Publishing copies the rebuilt database to the website's data folder (PUBLISH_DIR, /publish in the container) under a
temporary name and renames it, so the site never sees a half-copied file; the site notices and reloads by itself.
Keyed APIs (Adzuna, Jooble) reuse their cached results unless *_REFRESH=1 in .env, so no paid calls are spent.
Everything is logged to data/refresh.log.
"""
from __future__ import annotations

import datetime as dt
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LOG = ROOT / "data" / "refresh.log"
PUBLISH = Path(os.environ.get("PUBLISH_DIR", "/publish"))
BACKUP = Path(os.environ.get("BACKUP_DIR", "/backup"))


def log(msg):
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(msg + "\n")
    print(msg, flush=True)


STATUS = ROOT / "data" / "refresh_status.json"
FAILED: list = []  # this run's failed steps, for health.py (and the Unraid notification)


def step(*args):
    """one pipeline script; a failing step is logged and the run goes on"""
    log(f"--- {dt.datetime.now():%Y-%m-%d %H:%M} {' '.join(args)}")
    with open(LOG, "a", encoding="utf-8") as f:
        r = subprocess.run([sys.executable, "-I", *args], cwd=ROOT, stdout=f, stderr=subprocess.STDOUT)
    if r.returncode:
        log(f"    exit {r.returncode}")
        FAILED.append(f"{' '.join(args)} (exit {r.returncode})")
    return r.returncode


def publish():
    src = ROOT / "data" / "city_resources.db"
    if not PUBLISH.exists():
        log(f"publish: {PUBLISH} is not mounted; nothing copied")
        FAILED.append("publish (website data folder not mounted)")
        return
    try:
        tmp = PUBLISH / "city_resources.db.new"
        shutil.copyfile(src, tmp)
        os.replace(tmp, PUBLISH / "city_resources.db")
        log(f"database published to {PUBLISH}")
    except OSError as e:
        log(f"publish failed: {e}")
        FAILED.append(f"publish ({e})")


def backup():
    sys.path.insert(0, str(ROOT))
    import backup_server
    try:
        if backup_server.run(PUBLISH, BACKUP):
            FAILED.append("backup (folder missing)")
    except Exception as e:  # noqa: BLE001  report it; the run itself is done
        log(f"backup failed: {e}")
        FAILED.append(f"backup ({type(e).__name__}: {e})")


def daily():
    step("collect.py", "--only", "tor_shelter_occupancy")
    step("normalize.py")
    publish()
    backup()


def weekly():
    step("collect.py", "--ats-known")
    step("normalize.py")
    for s in ("enrich_hours.py", "enrich_about.py", "enrich_geo.py", "enrich_forms.py"):
        step(s)
    step("normalize.py")
    step("build_dashboard.py")
    publish()


def monthly():
    # emergency departments: names, addresses and which wait source is which (the site fetches the waits itself);
    # portal/er_sites.json is in the folder the website serves, so it is live once written
    step("build_er_sites.py")
    step("collect.py", "--only", "ats_boards", "--ats-full")
    step("normalize.py")
    publish()
    step("check_links.py", "--gap", "15")
    step("check_links.py", "--opportunities", "--gap", "15")
    step("normalize.py")
    step("build_dashboard.py")
    publish()
    # websites to read: new listings, and sites last read over 180 days ago (fetched now; a person reads them later:
    # check_sites.py todo, then batch N, answers in data/site_checks/answers.jsonl)
    step("check_sites.py", "collect", "--limit", "400", "--stale-days", "180")
    step("check_sites.py", "todo")


RUNS = {"daily": daily, "weekly": weekly, "monthly": monthly}


def main(argv):
    kind = argv[0] if argv else "weekly"
    if kind not in RUNS:
        print(__doc__)
        return 2
    started = dt.datetime.now().isoformat(timespec="seconds")
    log(f"===== {dt.datetime.now():%Y-%m-%d %H:%M} refresh {kind} =====")
    try:
        RUNS[kind]()
    except Exception as e:  # noqa: BLE001  a crash of the run itself is reported like a failed step
        log(f"run stopped: {type(e).__name__}: {e}")
        FAILED.append(f"the run stopped ({type(e).__name__}: {e})")
    log(f"===== {dt.datetime.now():%Y-%m-%d %H:%M} done{' with failures' if FAILED else ''} =====")
    import json
    status = json.loads(STATUS.read_text()) if STATUS.exists() else {}
    status[kind] = {"started": started, "finished": dt.datetime.now().isoformat(timespec="seconds"), "failed": FAILED}
    STATUS.write_text(json.dumps(status, indent=1))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
