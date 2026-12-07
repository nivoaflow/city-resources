"""Review jobs, programs and listing updates sent in through the site. Nothing is published until approved here.

    python -I review_submissions.py                    list pending submissions
    python -I review_submissions.py all                list everything
    python -I review_submissions.py show R-1A2B3C      everything about one, with the automatic checks
    python -I review_submissions.py approve R-1A2B3C   publish it on the next rebuild (python -I normalize.py)
    python -I review_submissions.py reject R-1A2B3C "reason"

Before approving a job: check the employer is real (its own website, a phone number you can look up), the pay is
stated, and nothing asks applicants for money, ID or banking details. Before approving a program or an update: check
the person works there (email on the organization's domain, or call the number on its website).
"""
from __future__ import annotations

import datetime as dt
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))  # -I leaves the script folder off the path
import submissions as SUB  # noqa: E402

DB = ROOT / "data" / "city_resources.db"
JOB_COLS = ["ref", "title", "organization", "org_website", "city", "location", "job_type", "work_mode", "pay_min",
            "pay_max", "pay_period", "hours", "description", "how_to_apply", "closing_date", "approved_at"]
PROG_COLS = ["ref", "kind", "title", "organization", "address", "city", "phone", "email", "website", "description",
             "who_for", "how_to_get_in", "cost", "languages", "hours", "charity_bn", "service_id", "listing_name",
             "listing_address", "need", "approved_at"]


def tables(con):
    con.execute(f"CREATE TABLE IF NOT EXISTS submitted_jobs({', '.join(c + ' TEXT' for c in JOB_COLS)}, PRIMARY KEY(ref))")
    con.execute(f"CREATE TABLE IF NOT EXISTS submitted_programs({', '.join(c + ' TEXT' for c in PROG_COLS)}, PRIMARY KEY(ref))")


def find(items, ref):
    for x in items:
        if x["ref"].upper() == ref.upper():
            return x
    sys.exit(f"no submission {ref}")


def charity_check(con, f):
    if not con.execute("select 1 from sqlite_master where name='raw_cra_charities'").fetchone():
        return None
    if f.get("charity_bn"):
        r = con.execute("select legal_name, city from raw_cra_charities where bn=?", (f["charity_bn"].replace(" ", ""),)).fetchone()
        return f"charity number {f['charity_bn']}: " + (f"{r[0]} ({r[1]})" if r else "NOT FOUND in the CRA list (Ontario)")
    r = con.execute("select bn, legal_name from raw_cra_charities where lower(name)=lower(?) or lower(legal_name)=lower(?)",
                    (f.get("organization", ""), f.get("organization", ""))).fetchone()
    return f"registered charity with this name: {r[1]} ({r[0]})" if r else "no registered charity with exactly this name"


def show(x, con):
    print(f"\n{x['ref']}  {x['kind'].upper()}  {x['status']}  received {x['received_at']}")
    for w in x.get("warnings") or []:
        print(f"  ! {w}")
    c = charity_check(con, x["fields"])
    if c:
        print(f"  · {c}")
    for k, v in x["fields"].items():
        print(f"  {k:16} {v}")
    if x.get("review"):
        print(f"  review: {x['review']}")


def main(argv):
    sys.stdout.reconfigure(encoding="utf-8")
    items = SUB.load()
    con = sqlite3.connect(DB, timeout=60)
    cmd = argv[0] if argv else "list"
    if cmd in ("list", "all"):
        rows = [x for x in items if cmd == "all" or x["status"] == "pending"]
        if not rows:
            print("nothing to review")
        for x in rows:
            f = x["fields"]
            print(f"{x['ref']}  {x['status']:8}  {x['kind']:7}  {f.get('title') or f.get('listing_name') or ''} — "
                  f"{f.get('organization', '')}  {'(' + str(len(x['warnings'])) + ' warnings)' if x.get('warnings') else ''}")
        return
    x = find(items, argv[1])
    if cmd == "show":
        show(x, con)
        return
    now = dt.datetime.now().isoformat(timespec="seconds")
    if cmd == "approve":
        tables(con)
        f = dict(x["fields"], ref=x["ref"], kind=x["kind"], approved_at=now)
        if x["kind"] == "job":
            con.execute(f"INSERT OR REPLACE INTO submitted_jobs({','.join(JOB_COLS)}) VALUES({','.join('?' * len(JOB_COLS))})",
                        [None if f.get(c) is None else str(f.get(c)) for c in JOB_COLS])
        else:
            con.execute(f"INSERT OR REPLACE INTO submitted_programs({','.join(PROG_COLS)}) VALUES({','.join('?' * len(PROG_COLS))})",
                        [None if f.get(c) is None else str(f.get(c)) for c in PROG_COLS])
        con.commit()
        x["status"], x["review"] = "approved", f"approved {now}"
        print(f"{x['ref']} approved: it appears after the next rebuild (python -I normalize.py)")
    elif cmd == "reject":
        x["status"], x["review"] = "rejected", f"rejected {now}: {' '.join(argv[2:]) or 'no reason given'}"
        con.execute("DELETE FROM submitted_jobs WHERE ref=?", (x["ref"],)) if con.execute(
            "select 1 from sqlite_master where name='submitted_jobs'").fetchone() else None
        con.execute("DELETE FROM submitted_programs WHERE ref=?", (x["ref"],)) if con.execute(
            "select 1 from sqlite_master where name='submitted_programs'").fetchone() else None
        con.commit()
        print(f"{x['ref']} rejected")
    else:
        sys.exit(__doc__)
    SUB.save_all(items)


if __name__ == "__main__":
    main(sys.argv[1:])
