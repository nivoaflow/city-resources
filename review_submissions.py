"""Review jobs, programs and listing corrections sent in through the site.

Nothing is published until a person has verified it and approved it here, and every approval records how it was
verified. Jobs, new programs and corrections all follow the same rule.

    python -I review_submissions.py                         list pending submissions
    python -I review_submissions.py all                     list everything
    python -I review_submissions.py show R-1A2B3C           everything about one: the automatic checks, what to verify,
                                                            and for a correction, the listing now next to the change
    python -I review_submissions.py approve R-1A2B3C --verified "how you checked it"
    python -I review_submissions.py reject R-1A2B3C "reason"
    python -I review_submissions.py revert R-1A2B3C "reason"   take back an approval; the next rebuild restores the sources
    python -I review_submissions.py feedback                listings people said were wrong, most first (check these first)
    python -I review_submissions.py purge                   apply the retention rules in the privacy notice (run weekly)

Then rebuild (python -I normalize.py) for approvals and reverts to show on the site.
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
VOL_COLS = ["ref", "title", "organization", "org_website", "city", "location", "work_mode", "description", "commitment",
            "requirements", "how_to_apply", "closing_date", "approved_at"]
PROG_COLS = ["ref", "kind", "title", "organization", "address", "city", "phone", "email", "website", "description",
             "who_for", "how_to_get_in", "cost", "languages", "hours", "charity_bn", "service_id", "listing_name",
             "listing_address", "need", "approved_at"]


def tables(con):
    con.execute(f"CREATE TABLE IF NOT EXISTS submitted_jobs({', '.join(c + ' TEXT' for c in JOB_COLS)}, PRIMARY KEY(ref))")
    con.execute(f"CREATE TABLE IF NOT EXISTS submitted_volunteer({', '.join(c + ' TEXT' for c in VOL_COLS)}, PRIMARY KEY(ref))")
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


CHECKLIST = {
    "job": ["The employer is real: find its own website and a phone number yourself (not from the submission).",
            "The person works there: email on the employer's domain, or call the employer's main number and ask.",
            "The job is real: it is on the employer's own careers page, or the employer confirms it by phone.",
            "The pay is stated, and nothing asks applicants for money, ID or banking details before hiring."],
    "program": ["The organization is real: its own website, a phone number you find yourself, or its CRA charity number.",
                "The person works there: email on the organization's domain, or call its main number and ask.",
                "The program exists as described: it is on the organization's website, or the organization confirms it."],
    "volunteer": ["The organization is real: its own website, a phone number you find yourself, or its CRA charity number.",
                  "The person works there: email on the organization's domain, or call its main number and ask.",
                  "Volunteers are not asked to pay, and the role is not unpaid work that should be a paid job.",
                  "Roles with children or vulnerable people mention the screening (police check) the organization does."],
    "update": ["The person works there: email on the organization's own domain, or call the number ALREADY in the listing.",
               "Any new phone, email or website is confirmed by calling the number already in the listing, never the new one.",
               "A place said to be closed or moved is confirmed the same way before approving."],
}


def show(x, con):
    print(f"\n{x['ref']}  {x['kind'].upper()}  {x['status']}  received {x['received_at']}")
    for w in x.get("warnings") or []:
        print(f"  ! {w}")
    c = charity_check(con, x["fields"])
    if c:
        print(f"  · {c}")
    if x["kind"] == "update":
        before = x.get("listing_before") or {}
        print("\n  field            now in the directory  ->  proposed")
        for k in ("name", "address", "phone", "email", "website", "description", "application", "hours", "eligibility",
                  "cost", "languages"):
            new = x["fields"].get({"application": "how_to_get_in", "eligibility": "who_for"}.get(k, k))
            if new and str(new) != str(before.get(k) or ""):
                print(f"  {k:16} {str(before.get(k) or '(none)')[:70]}\n  {'':16} -> {str(new)[:200]}")
        print(f"  their note       {x['fields'].get('changes', '')}")
        print(f"  sender           {x['fields'].get('contact_name')} <{x['fields'].get('contact_email')}> "
              f"{x['fields'].get('contact_phone', '')} {x['fields'].get('contact_role', '')}")
    else:
        for k, v in x["fields"].items():
            print(f"  {k:16} {v}")
    print("\n  Before approving, check:")
    for item in CHECKLIST[x["kind"]]:
        print(f"   [ ] {item}")
    if x.get("needs_verification"):
        print(f"   [ ] Verify by phone, using the number already listed: {', '.join(x['needs_verification'])}")
    if x.get("review"):
        print(f"\n  review: {x['review']}")


def feedback():
    """'Was this right?' answers per listing: the ones most often marked wrong first"""
    import json
    f = ROOT / "data" / "feedback.jsonl"
    if not f.exists():
        print("no answers yet")
        return
    tally = {}
    for line in f.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        x = json.loads(line)
        t = tally.setdefault(x.get("key") or x["service_id"], {"name": x.get("name"), "id": x["service_id"], "yes": 0, "no": 0, "last": ""})
        t["yes" if x["right"] else "no"] += 1
        t["last"] = max(t["last"], x["at"])
    rows = sorted(tally.values(), key=lambda t: (-t["no"], -(t["no"] / max(1, t["yes"] + t["no"]))))
    print("  no  yes  listing (page #/service/<id>)")
    for t in rows[:40]:
        print(f"  {t['no']:3} {t['yes']:4}  {t['name']}  #/service/{t['id']}  last answer {t['last'][:10]}")


def purge(items=None, now=None, folder=None):
    """the retention promised in the privacy notice: contact details of decided submissions are removed after 180 days,
    rejected and reverted submissions are deleted after 180 days, 'Suggest an update' notes after 365 days.
    Runs where the files are written (the server does it every day); the files are read and rewritten under the
    same lock the site holds while saving a new one, so nothing sent at that moment is lost.
    folder: apply the same schedule to a copy of the files kept elsewhere (the PC's nightly backups)."""
    import json
    now = now or dt.datetime.now()
    def decided(x):  # "approved 2026-12-07T14:00:00" / "rejected 2026-12-07T14:00:00: reason"
        parts = str(x.get("review") or "").split(" ", 2)
        return dt.datetime.fromisoformat(parts[1].rstrip(":")) if len(parts) > 1 else None
    if folder is not None:  # a backup copy: the same rules, on that folder's files
        sub_file, sfile = Path(folder) / "submissions.jsonl", Path(folder) / "suggestions.jsonl"
        load = lambda: [json.loads(x) for x in sub_file.read_text(encoding="utf-8").splitlines() if x.strip()] if sub_file.exists() else []
        def save(rows):
            sub_file.write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in rows), encoding="utf-8")
    else:
        sub_file, sfile, load, save = SUB.FILE, ROOT / "data" / "suggestions.jsonl", SUB.load, SUB.save_all
    with SUB._lock:
        items = load() if items is None else items
        keep, scrubbed, dropped = [], 0, 0
        for x in items:
            when = decided(x) if x["status"] != "pending" else None
            old = when is not None and (now - when).days > 180
            if old and x["status"] in ("rejected", "reverted"):
                dropped += 1
                continue
            if old and any(k.startswith("contact_") for k in x["fields"]):
                x["fields"] = {k: v for k, v in x["fields"].items() if not k.startswith("contact_")}
                scrubbed += 1
            keep.append(x)
        if (scrubbed or dropped) and (items or sub_file.exists()):
            save(keep)
        n_s = 0
        if sfile.exists():
            rows = [json.loads(l) for l in sfile.read_text(encoding="utf-8").splitlines() if l.strip()]
            fresh = [r for r in rows if (now - dt.datetime.fromisoformat(r.get("at", now.isoformat()))).days <= 365]
            n_s = len(rows) - len(fresh)
            if n_s:
                tmp = sfile.with_suffix(".tmp")
                tmp.write_text("".join(json.dumps(r) + chr(10) for r in fresh), encoding="utf-8")
                tmp.replace(sfile)
    print(f"purge: contact details removed from {scrubbed}, {dropped} rejected/reverted deleted, {n_s} old suggestions deleted",
          flush=True)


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
    if cmd == "purge":
        return purge(items)
    if cmd == "feedback":
        return feedback()
    x = find(items, argv[1])
    if cmd == "show":
        show(x, con)
        return
    now = dt.datetime.now().isoformat(timespec="seconds")
    if cmd == "approve":
        if x["status"] == "approved":
            sys.exit(f"{x['ref']} is already approved")
        note = argv[argv.index("--verified") + 1] if "--verified" in argv and argv.index("--verified") + 1 < len(argv) else ""
        if len(note.strip()) < 10:
            show(x, con)
            sys.exit("\nNot approved: say how you verified it, e.g.\n  approve " + x["ref"] +
                     ' --verified "called 416-555-0100 from their website, spoke to the program manager"')
        tables(con)
        f = dict(x["fields"], ref=x["ref"], kind=x["kind"], approved_at=now)
        if x["kind"] == "volunteer":
            con.execute(f"INSERT OR REPLACE INTO submitted_volunteer({','.join(VOL_COLS)}) VALUES({','.join('?' * len(VOL_COLS))})",
                        [None if f.get(c) is None else str(f.get(c)) for c in VOL_COLS])
        elif x["kind"] == "job":
            con.execute(f"INSERT OR REPLACE INTO submitted_jobs({','.join(JOB_COLS)}) VALUES({','.join('?' * len(JOB_COLS))})",
                        [None if f.get(c) is None else str(f.get(c)) for c in JOB_COLS])
        else:
            con.execute(f"INSERT OR REPLACE INTO submitted_programs({','.join(PROG_COLS)}) VALUES({','.join('?' * len(PROG_COLS))})",
                        [None if f.get(c) is None else str(f.get(c)) for c in PROG_COLS])
        con.commit()
        x["status"], x["review"], x["verified"] = "approved", f"approved {now}", note.strip()
        print(f"{x['ref']} approved (verified: {note.strip()}). It appears after the next rebuild (python -I normalize.py)")
    elif cmd in ("reject", "revert"):
        if cmd == "revert" and x["status"] != "approved":
            sys.exit(f"{x['ref']} is not approved, nothing to revert")
        why = " ".join(a for a in argv[2:]) or "no reason given"
        x["status"], x["review"] = ("rejected" if cmd == "reject" else "reverted"), f"{cmd}ed {now}: {why}"
        for t in ("submitted_jobs", "submitted_programs", "submitted_volunteer"):
            if con.execute("select 1 from sqlite_master where name=?", (t,)).fetchone():
                con.execute(f"DELETE FROM {t} WHERE ref=?", (x["ref"],))
        con.commit()
        print(f"{x['ref']} {x['status']}" + (": the listing goes back to its sources on the next rebuild" if cmd == "revert" else ""))
    else:
        sys.exit(__doc__)
    SUB.save_all(items)


if __name__ == "__main__":
    main(sys.argv[1:])
