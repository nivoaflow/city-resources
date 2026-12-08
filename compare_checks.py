"""Compare the main website readings (data/site_checks/answers.jsonl) with a second, independent reading
(data/site_checks/check_*.jsonl) and list the sites where they disagree on something that matters:
status (open, closed, spam, wrong city), opening hours, or a different address on the site.

    python -I compare_checks.py            disagreements, most serious first
    python -I compare_checks.py --first "first_a_*.jsonl" --second "check_b_*.jsonl"   compare two other readings
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "portal"))
from hours import parse_hours  # noqa: E402

DIR = ROOT / "data" / "site_checks"
SERIOUS = {"closed", "bad site", "wrong site", "not toronto"}


def load(paths):
    out = {}
    for p in paths:
        for line in p.read_text(encoding="utf-8").splitlines():
            if line.strip():
                a = json.loads(line)
                out.setdefault(a["website"], []).append(a)
    return out


def week(text):
    s = parse_hours(text) if text else {"kind": "none", "week": {}}
    return s["kind"], json.dumps(s.get("week") or {}, sort_keys=True)


def main():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--first", default="answers.jsonl")
    ap.add_argument("--second", default="check_haiku_*.jsonl")
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    mine = load(sorted(DIR.glob(a.first)))
    second = load(sorted(DIR.glob(a.second)))
    rows = []
    for w, theirs in second.items():
        ours = mine.get(w)
        if not ours:
            rows.append((3, w, "only in the second reading", "", ""))
            continue
        b = theirs[-1]
        our_status = {a.get("status") for a in ours}
        their_status = b.get("status")
        if (our_status & SERIOUS) != ({their_status} & SERIOUS):
            rows.append((0, w, "status", "/".join(sorted(our_status)), their_status))
        elif "ok" in our_status and their_status == "no info":
            rows.append((2, w, "status", "ok", "no info"))
        elif our_status == {"no info"} and their_status == "ok":
            rows.append((2, w, "status", "no info", "ok"))
        our_hours = [a.get("hours") for a in ours if a.get("hours")]
        if b.get("hours") or our_hours:
            ok_match = any(week(h) == week(b.get("hours")) for h in our_hours) if b.get("hours") else False
            if not ok_match:
                rows.append((1, w, "hours", " | ".join(our_hours) or "(none)", b.get("hours") or "(none)"))
        our_addr = any(a.get("address_on_site") for a in ours)
        if our_addr != bool(b.get("address_on_site")):
            rows.append((1, w, "address on site", next((a["address_on_site"] for a in ours if a.get("address_on_site")), "(none)"),
                         b.get("address_on_site") or "(none)"))
    rows.sort()
    label = {0: "SERIOUS", 1: "check", 2: "minor", 3: "info"}
    for lvl, w, what, a, b in rows:
        print(f"[{label[lvl]}] {w}\n  {what}: mine = {a}\n  {' ' * len(what)}  second = {b}")
    n = len(second)
    print(f"\n{n} sites read twice; {sum(1 for r in rows if r[0] == 0)} serious, {sum(1 for r in rows if r[0] == 1)} to check, "
          f"{sum(1 for r in rows if r[0] == 2)} minor")


if __name__ == "__main__":
    main()
