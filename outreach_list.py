"""Build the agency outreach list: who to ask to check their own listings, most useful first.

Groups Toronto listings by organization (website domain, else email domain, else name), with the public contact
details the listings already show, how many listings each has, what is missing or unconfirmed, and a permanent
"Update this listing" link for each listing (it survives rebuilds). Nothing is sent: see outreach/agency-requests.md.

    python -I outreach_list.py --site https://example.ca     (writes data/outreach/agency-contacts.csv and agency-links.csv)
"""
from __future__ import annotations

import argparse
import re
import sqlite3
import sys
import urllib.parse
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent
DB = ROOT / "data" / "city_resources.db"
OUT = ROOT / "data" / "outreach"
PORTALS = re.compile(r"(?:^|\.)(?:toronto\.ca|ontario\.ca|canada\.ca|navigi\.ca|211central\.ca|google\.|facebook\.com|"
                     r"instagram\.com|gmail\.com|hotmail\.com|yahoo\.c|outlook\.com|rogers\.com|bell\.net|sympatico\.ca)")


ALIAS = {"torontopubliclibrary.ca": "tpl.ca"}


def domain(v):
    d = re.sub(r"^https?://", "", str(v or "").lower()).split("/")[0].removeprefix("www.")
    return ALIAS.get(d, d) if "." in d and not PORTALS.search(d) else ""


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--site", default="{SITE}", help="the directory's public address, for the update links")
    a = ap.parse_args(argv)
    con = sqlite3.connect(DB)
    df = pd.read_sql("select service_id, history_key, name, program, phone, email, website, hours, application, "
                     "record_current, source_id, charity_name from services where is_toronto=1 and coalesce(is_duplicate,0)=0 "
                     "and history_key is not null", con)
    df["org_key"] = [domain(w) or (str(e).split("@")[-1].lower() if isinstance(e, str) and "@" in e and not PORTALS.search(str(e).split("@")[-1]) else "")
                     or re.sub(r"\s+-\s+.*$", "", str(n)).strip().lower() for w, e, n in zip(df.website, df.email, df.name)]
    df["link"] = [f"{a.site}/#/submit?kind=update&key={urllib.parse.quote(k)}" for k in df.history_key]
    rows = []
    for key, g in df.groupby("org_key"):
        names = g.charity_name.dropna().tolist() or [re.sub(r"\s+-\s+.*$", "", n).strip() for n in g.name]
        counts = pd.Series(names).value_counts()
        if counts.iloc[0] >= 2 or len(g) == 1:
            org = counts.index[0]
        else:  # every listing has its own name (buildings, branches): the program or the website names the organization
            progs = g.program.dropna().value_counts()
            org = progs.index[0] if len(progs) and progs.iloc[0] >= 2 else (key or counts.index[0])
        emails = [e for e in g.email.dropna().unique() if isinstance(e, str) and "@" in e][:3]
        phones = [p for p in g.phone.dropna().unique()][:2]
        site = next((w for w in g.website.dropna() if domain(w)), "")
        n = len(g)
        unconf = int((g.record_current == 0).sum())
        no_hours = int(g.hours.isna().sum() + (g.hours == "").sum())
        no_intake = int(g.application.isna().sum() + (g.application == "").sum())
        rows.append(dict(organization=org, listings=n, unconfirmed=unconf, missing_hours=no_hours, missing_how_to_get_in=no_intake,
                         email="; ".join(emails), phone="; ".join(phones), website=site,
                         contact_by="email" if emails else ("phone" if phones else "website contact page"),
                         priority=n + 2 * unconf + no_hours + no_intake))
    out = pd.DataFrame(rows).sort_values(["priority", "listings"], ascending=False)
    OUT.mkdir(parents=True, exist_ok=True)
    out.to_csv(OUT / "agency-contacts.csv", index=False, encoding="utf-8-sig")
    df.assign(organization=df.org_key.map(dict(zip([r for r in df.org_key.unique()], df.org_key.unique()))))[
        ["org_key", "name", "program", "link"]].sort_values(["org_key", "name"]).to_csv(OUT / "agency-links.csv", index=False,
                                                                                    encoding="utf-8-sig")
    sys.stdout.reconfigure(encoding="utf-8")
    print(f"{len(out)} organizations, {len(df)} listings; {int((out.contact_by == 'email').sum())} reachable by email, "
          f"{int((out.contact_by == 'phone').sum())} by phone only")
    print(out.head(15)[["organization", "listings", "unconfirmed", "missing_hours", "missing_how_to_get_in", "contact_by"]].to_string(index=False))


if __name__ == "__main__":
    main()
