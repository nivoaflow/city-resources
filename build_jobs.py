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

import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))  # -I leaves the script folder off the path
import pay as P  # noqa: E402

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


EDUCATION = [  # Job Bank's wording -> plain words
    (r"^No degree", "No diploma needed"), (r"^Secondary", "High school"), (r"apprenticeship|trades", "Trade certificate"),
    (r"3 months to less than 1 year", "College certificate (under 1 year)"),
    (r"1 year to 2 years", "College diploma (1 to 2 years)"), (r"more than 2 years", "College diploma (over 2 years)"),
    (r"^College", "College"), (r"Bachelor", "Bachelor's degree"), (r"Master", "Master's degree"),
    (r"(?i)doctor|ph\.?d", "Doctorate"), (r"(?i)university certificate", "University certificate")]
EXPERIENCE = {"No experience": "No experience needed", "Experience an asset": "Experience an asset",
              "1 to less than 7 months": "Up to 6 months", "7 months to less than 1 year": "7 months to 1 year",
              "1 year to less than 2 years": "1 to 2 years", "2 years to less than 3 years": "2 to 3 years",
              "3 years to less than 5 years": "3 to 5 years", "5 years or more": "5 years or more"}
SCHEDULE = [("day", "Day"), ("morning", "Morning"), ("early", "Early morning"), ("evening", "Evening"),
            ("night", "Night"), ("weekend", "Weekend"), ("shift", "Shifts"), ("oncall", "On call"),
            ("flex", "Flexible hours"), ("overtime", "Overtime")]
BENEFITS = [("salary_condition_medical", "Health"), ("salary_condition_dental", "Dental"), ("condition_vision_care", "Vision"),
            ("salary_condition_group_insurance", "Group insurance"), ("salary_condition_life_insurance", "Life insurance"),
            ("salary_condition_disability", "Disability insurance"), ("salary_condition_pension", "Pension"),
            ("salary_condition_rrsp", "RRSP"), ("salary_condition_resp", "RESP"), ("salary_condition_bonus", "Bonus"),
            ("salary_condition_commission", "Commission"), ("salary_condition_gratuity", "Tips"),
            ("salary_condition_mileage", "Mileage paid"), ("salary_condition_other_benefits", "Other benefits")]
PERKS = {"health insurance": "Health", "dental": "Dental", "vision": "Vision", "retirement": "Retirement savings",
         "pension": "Pension", "rrsp": "RRSP", "parental leave": "Parental leave", "mental health": "Mental health support",
         "equity": "Equity", "bonus": "Bonus", "learning budget": "Learning budget", "remote stipend": "Home office allowance",
         "flexible hours": "Flexible hours", "unlimited pto": "Unlimited paid time off", "paid time off": "Paid time off",
         "gym": "Fitness", "wellness": "Wellness", "commuter benefits": "Transit benefit"}


def employer_name(name, token):
    """the employer's own name, tidied ('NELSON EDUCATION LTD' -> 'Nelson Education Ltd'); the board's id if none was found"""
    import tidy
    n = re.sub(r"\s+", " ", str(name or "")).strip()
    if n and len(n) <= 80:
        return tidy.name_case(n)
    return str(token or "").replace("-", " ").replace("_", " ").title()


def yes(v):
    return str(v or "").strip().lower() in ("yes", "y", "true", "1")


def education_words(v):
    v = str(v or "").strip()
    if not v or v.startswith("*"):
        return None
    return next((w for rx, w in EDUCATION if re.search(rx, v)), v)


def hours_words(lo, hi, per):
    lo, hi = pay_num(lo), pay_num(hi)
    if not lo and not hi:
        return None
    per = {"Week": "a week", "Bi-weekly": "every two weeks", "Month": "a month", "Year": "a year"}.get(per or "Week", "a week")
    f = lambda x: f"{x:g}"
    return f"{f(lo)} to {f(hi)} hours {per}" if lo and hi and hi != lo else f"{f(hi or lo)} hours {per}"


def pay_num(v):
    try:
        x = float(v)
        return None if x != x else x
    except (TypeError, ValueError):
        return None


def pay_fields(lo, hi, period):
    """salary text and a yearly figure for sorting, after checking the period fits the figures"""
    lo, hi = pay_num(lo), pay_num(hi)
    per = P.fix_period(lo, hi, period)
    if not per:
        return "", None
    return P.pay_text(lo, hi, per), P.per_year(lo, hi, per)


STARTER_EXP = {"no experience needed", "entry level", "up to 6 months", "7 months to 1 year", "less than 1 year",
               "intern", "junior", "will train", "student", "internship"}
NO_DEGREE_EDU = {"no diploma needed", "high school", "high school or equivalent", "secondary school",
                 "secondary (high) school graduation certificate"}


def low_hour(salary):
    """the lowest pay a posting states, as an hourly figure (40 hours a week): '$55,000 to $65,000 a year' -> 26.44"""
    got = P.pay_from_text("Pay " + str(salary)) if salary else None
    if not got:
        return None
    lo, hi, per = got
    v = lo or hi
    per_hour = {"hour": 1, "day": 1 / 8, "week": 1 / 40, "two weeks": 1 / 80, "month": 12 / 2080, "year": 1 / 2080}.get(per)
    return round(v * per_hour, 2) if v and per_hour else None


def has(con, t):
    return con.execute("select 1 from sqlite_master where name=?", (t,)).fetchone() is not None


def cols(con, t):
    return {r[1] for r in con.execute(f"pragma table_info({t})")}


def build(con, write: bool = True) -> pd.DataFrame:
    rows = []
    blank = dict(hours=None, schedule=None, benefits=None, education=None, experience=None, openings=None, starts=None,
                 language=None)
    if has(con, "raw_fed_jobbank"):
        jb = pd.read_sql("select * from raw_fed_jobbank where is_latest=1", con).astype(object)
        jb = jb.where(jb.notna(), None)
        for r in jb.itertuples():
            prov = _LOOKUP.get(str(r.province_territory or "").lower())
            city = (r.city or "").strip() or None
            per = {"Hour": "hour", "Year": "year", "Week": "week", "Month": "month", "Day": "day",
                   "Bi-weekly": "two weeks"}.get(r.salary_per, "year")
            sal, yearly = pay_fields(r.salary_minimum, r.salary_maximum, per)
            q = urllib.parse.urlencode({"searchstring": r.job_title or "", "locationstring": f"{city or ''}, {prov or ''}".strip(", ")})
            sched = [w for k, w in SCHEDULE if yes(getattr(r, f"employment_term_{k}", None))]
            bens = [w for k, w in BENEFITS if yes(getattr(r, k, None))]
            n = pay_num(r.vacancy_count)
            start = str(r.employment_term_start_date or "").replace("/", "-")[:10]
            lang = str(r.official_language or "")
            rows.append(dict(source="Job Bank", title=(r.job_title or "").strip().capitalize(), employer=None,
                             city=city, province=prov, mode="Remote" if r.employment_term_telework == "Yes" else "In person",
                             type=job_type(r.employment_type, r.employment_term), salary=sal, pay_year=yearly,
                             posted=str(r.first_posting_date or "").replace("/", "-")[:10], category=r.noc21_code_name,
                             url=f"https://www.jobbank.gc.ca/jobsearch/jobsearch?{q}", url_kind="search",
                             hours=hours_words(r.hours_minimum, r.hours_maximum, r.hours_per),
                             schedule=", ".join(sched) or None, benefits=", ".join(bens) or None,
                             education=education_words(r.education_los),
                             experience=EXPERIENCE.get(str(r.experience_level or ""), r.experience_level or None),
                             openings=int(n) if n and n > 1 else None,
                             starts=start if re.match(r"20\d\d-\d\d-\d\d", start) else None,
                             language={"Bilingual": "English and French", "French": "French",
                                       "English or French": "English or French"}.get(lang)))
    if has(con, "raw_ats_boards"):
        ats = pd.read_sql("select * from raw_ats_boards", con).astype(object)
        have = cols(con, "raw_ats_boards")
        names = {(p, t): n for p, t, n in con.execute("select platform, token, name from ats_company_names where name is not null")} \
            if has(con, "ats_company_names") else {}
        for r in ats.where(ats.notna(), None).itertuples():
            city, prov = parse_place(r.location)
            mode = work_mode(r.work_mode, r.location)
            if (r.work_mode or "").lower() in ("onsite",):
                mode = "In person"
            g = (lambda k: getattr(r, k, None) if k in have else None)
            sal, yearly = pay_fields(g("pay_min"), g("pay_max"), g("pay_period"))
            rows.append(dict(blank, source="Employer career site", title=r.title,
                             employer=employer_name(names.get((r.platform, r.company_token)), r.company_token),
                             city=city, province=prov, mode=mode, type=job_type(g("job_type"), r.title), salary=sal,
                             pay_year=yearly, posted=str(r.posted or "")[:10], category=None, url=r.url, url_kind="posting",
                             experience=g("experience"), education=g("education")))
    if has(con, "raw_adzuna_toronto"):
        az = pd.read_sql("select * from raw_adzuna_toronto", con).astype(object)
        for r in az.where(az.notna(), None).itertuples():
            city, prov = parse_place(r.location)
            sal, yearly = pay_fields(r.salary_min, r.salary_max, "year")
            rows.append(dict(blank, source="Adzuna", title=r.title, employer=r.company, city=city or "Toronto", province=prov or "ON",
                             mode=work_mode(r.title), type=job_type(r.contract_time, r.title),
                             salary=sal, pay_year=yearly, posted=str(r.created or "")[:10],
                             category=(r.category or "").replace(" Jobs", ""), url=r.url, url_kind="posting"))
    if has(con, "raw_jooble_toronto"):
        jo = pd.read_sql("select * from raw_jooble_toronto", con).astype(object)
        for r in jo.where(jo.notna(), None).itertuples():
            city, prov = parse_place(r.location)
            got = P.pay_from_text("Pay " + str(r.salary)) if r.salary else None
            sal, yearly = pay_fields(*got) if got else (r.salary or "", None)
            rows.append(dict(blank, source="Jooble", title=r.title, employer=r.company, city=city or "Toronto", province=prov or "ON",
                             mode=work_mode(r.title, r.snippet), type=job_type(r.type), salary=sal, pay_year=yearly,
                             posted=str(r.updated or "")[:10], category=None, url=r.url, url_kind="posting"))
    if has(con, "raw_city_jobs"):
        for r in pd.read_sql("select * from raw_city_jobs", con).itertuples():
            d = pd.to_datetime(r.date, errors="coerce")
            rows.append(dict(blank, source="City of Toronto", title=str(r.title or "").title(), employer="City of Toronto",
                             city="Toronto", province="ON", mode="In person", type=job_type(r.position_type),
                             salary="", pay_year=None, posted="" if pd.isna(d) else d.strftime("%Y-%m-%d"), category=r.job_stream,
                             url=r.url, url_kind="posting"))
    if has(con, "raw_freehire_postings"):
        fh = pd.read_sql("select * from raw_freehire_postings", con).astype(object)
        have = cols(con, "raw_freehire_postings")
        for r in fh.where(fh.notna(), None).itertuples():
            city, prov = parse_place(r.location)
            g = (lambda k: getattr(r, k, None) if k in have else None)
            sal, yearly = pay_fields(g("pay_min"), g("pay_max"), g("pay_period"))
            yrs = pay_num(g("experience_years"))
            perks = [PERKS.get(p.strip().lower(), p.strip().capitalize()) for p in str(g("perks") or "").split(",") if p.strip()]
            rows.append(dict(blank, source="freehire", title=r.title, employer=r.company, city=city or "Toronto", province=prov or "ON",
                             mode=work_mode(r.work_mode, r.location), type=job_type(r.employment_type, r.title), salary=sal,
                             pay_year=yearly, posted=str(r.posted_at or "")[:10], category=r.category, url=r.apply_url,
                             url_kind="posting", benefits=", ".join(dict.fromkeys(perks)) or None,
                             experience=(f"{yrs:g}+ years" if yrs else None) or g("seniority"),
                             education=g("education_level")))
    if has(con, "submitted_jobs"):  # posted by employers through the site and approved by a person
        today = pd.Timestamp.now().strftime("%Y-%m-%d")
        for r in pd.read_sql("select * from submitted_jobs", con).itertuples():
            posted = str(r.approved_at or "")[:10]
            closes = str(r.closing_date or "")[:10]
            if (closes and closes < today) or (not closes and posted < (pd.Timestamp.now() - pd.Timedelta(days=60)).strftime("%Y-%m-%d")):
                continue
            sal, yearly = pay_fields(r.pay_min, r.pay_max, r.pay_period)
            apply = str(r.how_to_apply or "").strip()
            url = apply if re.match(r"(?i)https?://", apply) else (f"mailto:{apply}" if "@" in apply and " " not in apply else
                                                                    (r.org_website if str(r.org_website or "").startswith("http")
                                                                     else f"https://{r.org_website}" if r.org_website else None))
            rows.append(dict(blank, source="Posted by employer", title=r.title, employer=r.organization,
                             city=(r.city or "Toronto").strip(), province="ON",
                             mode={"remote": "Remote", "hybrid": "Hybrid"}.get(str(r.work_mode or "").lower(), "In person"),
                             type=job_type(r.job_type, r.title), salary=sal, pay_year=yearly, posted=posted,
                             category=None, url=url, url_kind="posting", hours=r.hours or None, starts=None))
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    df["title"] = df["title"].fillna("").str.strip()
    df = df[df["title"] != ""]
    # the same job often appears on several boards: keep the first (most direct) copy, with any pay another copy states
    df["_k"] = (df["title"].str.lower().str.replace(r"\W+", " ", regex=True).str.strip() + "|" +
                df["employer"].fillna("").str.lower() + "|" + df["city"].fillna("").str.lower())
    order = {"Posted by employer": -1, "City of Toronto": 0, "Employer career site": 1, "Adzuna": 2, "Jooble": 3, "freehire": 4, "Job Bank": 5}
    df = df.assign(_o=df["source"].map(order)).sort_values("_o")
    named = df["employer"].notna()
    for c in ("salary", "pay_year", "benefits", "experience", "education"):
        v = df[c].where(df[c].notna() & (df[c].astype(str) != ""))
        df.loc[named, c] = v[named].groupby(df.loc[named, "_k"]).transform("first").reindex(df[named].index)
    df = df[~(df.duplicated("_k") & named)].drop(columns=["_k", "_o"])
    df["salary"] = df["salary"].fillna("")
    for c in ("experience", "education", "schedule", "hours", "benefits"):  # "Not applicable" says nothing
        df[c] = df[c].where(~df[c].astype(str).str.strip().str.lower().isin(
            ["not applicable", "not specified", "not stated", "n/a", "na", "none", "other", "unknown", "nan", ""]), None)
    # old postings: an aggregator's copy over 6 months old is probably closed; an employer board lists only open jobs,
    # but one first posted over 2 years ago is a standing "always hiring" ad, not a vacancy
    age = {"freehire": 180, "Adzuna": 180, "Jooble": 180, "Employer career site": 730}
    cut = df["source"].map(lambda s: (pd.Timestamp.now() - pd.Timedelta(days=age[s])).strftime("%Y-%m-%d") if s in age else "")
    old = (cut != "") & df["posted"].fillna("").ne("") & (df["posted"].fillna("") < cut)
    if old.any():
        print(f"left out {int(old.sum())} old postings")
    df = df[~old]
    toronto = df["city"].fillna("").str.lower().isin(TORONTO_PARTS) & (df["province"].fillna("ON") == "ON")
    df.loc[toronto, ["city", "province"]] = ["Toronto", "ON"]
    df["city"] = df["city"].replace({"Montréal": "Montreal", "Québec": "Quebec City", "Quebec": "Quebec City"})
    df["province_name"] = df["province"].map(PROVINCE_NAMES)
    df["mode"] = df["mode"].replace("", "Not stated")
    df["type"] = df["type"].replace("", "Not stated")
    # for people starting out or starting over: what Job Bank and the boards say about experience and schooling
    exp, edu, title = (df[c].fillna("").astype(str).str.strip().str.lower() for c in ("experience", "education", "title"))
    senior = title.str.contains(r"\b(?:senior|sr\.?|lead|manager|director|principal|head of|chief|vp)\b")
    df["starter"] = ((exp.isin(STARTER_EXP) | df["type"].eq("Internship / co-op") |
                      title.str.contains(r"\b(?:entry[- ]level|junior|trainee|apprentice|student|summer|co-?op|intern(?:ship)?|"
                                         r"no experience|will train)\b")) & ~senior).astype(int)
    df["no_degree"] = edu.isin(NO_DEGREE_EDU).astype(int)
    df["pay_hour_min"] = df["salary"].map(low_hour)
    print(f"jobs for people starting out: {int(df.starter.sum())}; no degree needed: {int(df.no_degree.sum())}; "
          f"hourly pay known: {int(df.pay_hour_min.notna().sum())}")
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
    print("with pay:", (d["salary"] != "").groupby(d["source"]).mean().round(2).to_string())
