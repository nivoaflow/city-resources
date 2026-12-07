"""Build the `jobs` table: one row per showable job posting, with city, province, work mode and job type
parsed out so the portal can filter on them.

Sources: Job Bank (latest month, all Ontario), employer career boards (all Canada), Adzuna, Jooble, City of
Toronto, freehire. Called from normalize.py; also runnable alone:
    python -I build_jobs.py
"""
from __future__ import annotations

import re
import sqlite3
import urllib.parse
from pathlib import Path

import pandas as pd

DB = Path(__file__).resolve().parent / "data" / "city_resources.db"

PROVINCES = {
    "ON": ["ontario", "on"], "QC": ["quebec", "québec", "qc"], "BC": ["british columbia", "bc", "b.c."],
    "AB": ["alberta", "ab"], "MB": ["manitoba", "mb"], "SK": ["saskatchewan", "sk"],
    "NS": ["nova scotia", "ns"], "NB": ["new brunswick", "nouveau brunswick", "nouveau-brunswick", "nb"],
    "NL": ["newfoundland and labrador", "newfoundland", "nl"], "PE": ["prince edward island", "pei", "pe"],
    "YT": ["yukon", "yt"], "NT": ["northwest territories", "nt"], "NU": ["nunavut", "nu"],
}
PROVINCE_NAMES = {"ON": "Ontario", "QC": "Quebec", "BC": "British Columbia", "AB": "Alberta", "MB": "Manitoba",
                  "SK": "Saskatchewan", "NS": "Nova Scotia", "NB": "New Brunswick", "NL": "Newfoundland and Labrador",
                  "PE": "Prince Edward Island", "YT": "Yukon", "NT": "Northwest Territories", "NU": "Nunavut"}
_LOOKUP = {name: code for code, names in PROVINCES.items() for name in names}
# cities we can place in a province even when the posting does not say which
KNOWN_CITIES = {
    "toronto": "ON", "north york": "ON", "scarborough": "ON", "etobicoke": "ON", "mississauga": "ON", "brampton": "ON",
    "markham": "ON", "vaughan": "ON", "richmond hill": "ON", "oakville": "ON", "burlington": "ON", "hamilton": "ON",
    "ottawa": "ON", "kitchener": "ON", "waterloo": "ON", "london": "ON", "windsor": "ON", "guelph": "ON",
    "barrie": "ON", "oshawa": "ON", "pickering": "ON", "ajax": "ON", "whitby": "ON", "kingston": "ON",
    "sudbury": "ON", "thunder bay": "ON", "st. catharines": "ON", "niagara falls": "ON", "cambridge": "ON",
    "montreal": "QC", "montréal": "QC", "quebec city": "QC", "québec": "QC", "laval": "QC", "gatineau": "QC",
    "vancouver": "BC", "burnaby": "BC", "surrey": "BC", "richmond": "BC", "victoria": "BC", "kelowna": "BC",
    "calgary": "AB", "edmonton": "AB", "banff": "AB", "winnipeg": "MB", "regina": "SK", "saskatoon": "SK",
    "halifax": "NS", "moncton": "NB", "fredericton": "NB", "saint john": "NB", "st. john's": "NL",
    "charlottetown": "PE", "whitehorse": "YT", "yellowknife": "NT", "iqaluit": "NU",
}
TORONTO_PARTS = ("toronto", "north york", "scarborough", "etobicoke", "east york", "york", "downtown toronto")


def parse_place(text: str | None):
    """'Montréal, Québec, Canada' -> ('Montréal', 'QC'); 'Canada - Remote' -> (None, None)."""
    if not text:
        return None, None
    first = re.split(r"[;|]| or ", str(text))[0]
    parts = [p.strip(" .()") for p in re.split(r",| - |/", first) if p.strip(" .()")]
    prov = city = None
    for p in parts:
        key = p.lower()
        if key in _LOOKUP and not prov:
            prov = _LOOKUP[key]
    for p in parts:
        key = p.lower()
        if key in _LOOKUP or key in ("canada", "remote", "hybrid", "onsite", "on-site", "anywhere", "across canada",
                                     "multiple locations", "various locations", "usa", "united states", "us"):
            continue
        if re.search(r"(?i)remote|hybrid|region|canada|united|province|office|multiple|various", p) or len(p) > 40:
            continue
        city = p
        break
    if city:
        c = city.lower()
        if c.startswith("city of "):
            city = city[8:]
            c = city.lower()
        if any(c == t or c.endswith(", " + t) for t in TORONTO_PARTS) or "city of toronto" in str(text).lower():
            city = "Toronto"
            c = "toronto"
        prov = prov or KNOWN_CITIES.get(c)
    elif "toronto" in str(text).lower():
        city, prov = "Toronto", "ON"
    return city, prov


def work_mode(*texts) -> str:
    t = " ".join(str(x) for x in texts if x).lower()
    if "hybrid" in t:
        return "Hybrid"
    if re.search(r"remote|telework|work from home|wfh|télétravail", t):
        return "Remote"
    if re.search(r"on-?site|in[- ]person|in office", t):
        return "In person"
    return ""


def job_type(*texts) -> str:
    t = " ".join(str(x) for x in texts if x).lower()
    if re.search(r"intern|co-?op|stage\b", t):
        return "Internship / co-op"
    if re.search(r"part[- ]?time|temps partiel", t):
        return "Part-time"
    if re.search(r"contract|term\b|temporary|seasonal|casual|fixed", t):
        return "Contract / temporary"
    if re.search(r"full[- ]?time|permanent|temps plein", t):
        return "Full-time"
    return ""


def money(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def salary_text(lo, hi, per="year"):
    lo, hi = money(lo), money(hi)
    if not lo and not hi:
        return ""
    unit = {"hour": "an hour", "year": "a year", "week": "a week", "month": "a month"}.get(per or "year", "")
    f = (lambda x: f"${x:,.2f}") if per == "hour" else (lambda x: f"${x:,.0f}")
    return f"{f(lo)} {unit}" if not hi or lo == hi or not lo else f"{f(lo)} to {f(hi)} {unit}"


def has(con, t):
    return con.execute("select 1 from sqlite_master where name=?", (t,)).fetchone() is not None


def build(con, write: bool = True) -> pd.DataFrame:
    rows = []
    if has(con, "raw_fed_jobbank"):
        jb = pd.read_sql("select * from raw_fed_jobbank where is_latest=1", con).astype(object)
        jb = jb.where(jb.notna(), None)
        for r in jb.itertuples():
            prov = _LOOKUP.get(str(r.province_territory or "").lower())
            city = (r.city or "").strip() or None
            per = {"Hour": "hour", "Year": "year", "Week": "week", "Month": "month"}.get(r.salary_per, "year")
            q = urllib.parse.urlencode({"searchstring": r.job_title or "", "locationstring": f"{city or ''}, {prov or ''}".strip(", ")})
            rows.append(dict(source="Job Bank", title=(r.job_title or "").strip().capitalize(), employer=None,
                             city=city, province=prov, mode="Remote" if r.employment_term_telework == "Yes" else "In person",
                             type=job_type(r.employment_type, r.employment_term), salary=salary_text(r.salary_minimum, r.salary_maximum, per),
                             posted=str(r.first_posting_date or "").replace("/", "-")[:10], category=r.noc21_code_name,
                             url=f"https://www.jobbank.gc.ca/jobsearch/jobsearch?{q}", url_kind="search"))
    if has(con, "raw_ats_boards"):
        ats = pd.read_sql("select * from raw_ats_boards", con).astype(object)
        for r in ats.where(ats.notna(), None).itertuples():
            city, prov = parse_place(r.location)
            mode = work_mode(r.work_mode, r.location)
            if (r.work_mode or "").lower() in ("onsite",):
                mode = "In person"
            rows.append(dict(source="Employer career site", title=r.title, employer=str(r.company_token or "").replace("-", " ").title(),
                             city=city, province=prov, mode=mode, type=job_type(r.title), salary="",
                             posted=str(r.posted or "")[:10], category=None, url=r.url, url_kind="posting"))
    if has(con, "raw_adzuna_toronto"):
        az = pd.read_sql("select * from raw_adzuna_toronto", con).astype(object)
        for r in az.where(az.notna(), None).itertuples():
            city, prov = parse_place(r.location)
            rows.append(dict(source="Adzuna", title=r.title, employer=r.company, city=city or "Toronto", province=prov or "ON",
                             mode=work_mode(r.title), type=job_type(r.contract_time, r.title),
                             salary=salary_text(r.salary_min, r.salary_max), posted=str(r.created or "")[:10],
                             category=(r.category or "").replace(" Jobs", ""), url=r.url, url_kind="posting"))
    if has(con, "raw_jooble_toronto"):
        jo = pd.read_sql("select * from raw_jooble_toronto", con).astype(object)
        for r in jo.where(jo.notna(), None).itertuples():
            city, prov = parse_place(r.location)
            rows.append(dict(source="Jooble", title=r.title, employer=r.company, city=city or "Toronto", province=prov or "ON",
                             mode=work_mode(r.title, r.snippet), type=job_type(r.type), salary=r.salary or "",
                             posted=str(r.updated or "")[:10], category=None, url=r.url, url_kind="posting"))
    if has(con, "raw_city_jobs"):
        for r in pd.read_sql("select * from raw_city_jobs", con).itertuples():
            d = pd.to_datetime(r.date, errors="coerce")
            rows.append(dict(source="City of Toronto", title=str(r.title or "").title(), employer="City of Toronto",
                             city="Toronto", province="ON", mode="In person", type=job_type(r.position_type),
                             salary="", posted="" if pd.isna(d) else d.strftime("%Y-%m-%d"), category=r.job_stream,
                             url=r.url, url_kind="posting"))
    if has(con, "raw_freehire_postings"):
        fh = pd.read_sql("select * from raw_freehire_postings", con).astype(object)
        for r in fh.where(fh.notna(), None).itertuples():
            city, prov = parse_place(r.location)
            rows.append(dict(source="freehire", title=r.title, employer=r.company, city=city or "Toronto", province=prov or "ON",
                             mode=work_mode(r.work_mode, r.location), type=job_type(r.employment_type, r.title), salary="",
                             posted=str(r.posted_at or "")[:10], category=r.category, url=r.apply_url, url_kind="posting"))
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    df["title"] = df["title"].fillna("").str.strip()
    df = df[df["title"] != ""]
    # the same job often appears on several boards: keep the first (most direct) copy
    df["_k"] = (df["title"].str.lower().str.replace(r"\W+", " ", regex=True).str.strip() + "|" +
                df["employer"].fillna("").str.lower() + "|" + df["city"].fillna("").str.lower())
    order = {"City of Toronto": 0, "Employer career site": 1, "Adzuna": 2, "Jooble": 3, "freehire": 4, "Job Bank": 5}
    df = df.assign(_o=df["source"].map(order)).sort_values("_o")
    df = df[~(df.duplicated("_k") & df["employer"].notna())].drop(columns=["_k", "_o"])
    toronto = df["city"].fillna("").str.lower().isin(TORONTO_PARTS) & (df["province"].fillna("ON") == "ON")
    df.loc[toronto, ["city", "province"]] = ["Toronto", "ON"]
    df["city"] = df["city"].replace({"Montréal": "Montreal", "Québec": "Quebec City", "Quebec": "Quebec City"})
    df["province_name"] = df["province"].map(PROVINCE_NAMES)
    df["mode"] = df["mode"].replace("", "Not stated")
    df["type"] = df["type"].replace("", "Not stated")
    if not write:
        return df
    df.to_sql("jobs", con, if_exists="replace", index_label="job_id")
    con.execute("CREATE INDEX IF NOT EXISTS jobs_prov ON jobs(province, city)")
    con.commit()
    return df


if __name__ == "__main__":
    import sys
    c = sqlite3.connect(DB, timeout=60)
    d = build(c, write="--dry-run" not in sys.argv)
    print(f"jobs={len(d)}")
    print(d.groupby("source").size().to_string())
    print(d["province"].fillna("?").value_counts().head(8).to_string())
    print(d["mode"].value_counts().to_string())
    print(d["type"].value_counts().to_string())
    print(d["city"].fillna("?").value_counts().head(12).to_string())
