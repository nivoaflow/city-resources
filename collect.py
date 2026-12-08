"""Collect open data relevant to the Community Resource & Opportunity Network
into a single SQLite database (data/city_resources.db).

Stage 1 (this file): download each open source into data/raw/<source_id>/ and
load it as a raw table, recording what was fetched in the `sources` catalog.
Stage 2 (normalize.py): build the unified `services` table and analysis tables.

Only openly licensed sources are fetched. 211's own API and website are not
accessed (key required / robots.txt disallows AI crawlers); they are recorded in
`access_attempts` instead.

Run:  python -I collect.py
"""
from __future__ import annotations

import argparse
import datetime as dt
import email.utils
import html
import io
import itertools
import json
import os
import re
import sqlite3
import sys
import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))  # -I leaves the script folder off the path
import pay  # noqa: E402
RAW = ROOT / "data" / "raw"
DB = ROOT / "data" / "city_resources.db"
UA = {"User-Agent": "city-resources-research/0.1 (open data collection)", "Accept": "*/*", "Connection": "close"}
TOR = "https://ckan0.cf.opendata.inter.prod-toronto.ca"
ONT = "https://data.ontario.ca"
NOW = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()

WELLBEING_211 = [
    "aboriginal-youth-services", "transitional-housing", "employment-resources",
    "mental-health", "parenting-programs", "lgbtq-resources", "recreation",
    "educational-support", "financial-services", "health-services",
    "refugee-housing", "legal-justice-support", "concurrent-disorder-programs",
    "disability-supports-services", "newcomer-settlement-services",
    "substance-use-treatment", "adult-education-upgrading",
    "affordable-housing-access", "alternative-adult-education",
    "sexual-health-services", "housing-eviction-help", "legal-support-advocacy",
    "life-skills-training",
]


def http_bytes(url: str, timeout: int = 180) -> bytes:
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def http_json(url: str) -> dict:
    return json.loads(http_bytes(url, 60))


def save_raw(source_id: str, name: str, data: bytes) -> Path:
    d = RAW / source_id
    d.mkdir(parents=True, exist_ok=True)
    p = d / name
    p.write_bytes(data)
    return p


def clean_cols(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df.columns = [
        re.sub(r"[^0-9a-zA-Z]+", "_", str(c)).strip("_").lower() or f"col{i}"
        for i, c in enumerate(df.columns)
    ]
    return df.loc[:, ~df.columns.duplicated()]


def read_csv_bytes(b: bytes) -> pd.DataFrame:
    for enc in ("utf-8-sig", "cp1252", "latin-1"):  # fast path: comma-separated
        try:
            df = pd.read_csv(io.BytesIO(b), encoding=enc, dtype=str)
            if df.shape[1] > 2:
                return df
        except Exception:
            continue
    for enc in ("utf-8-sig", "utf-16", "cp1252", "latin-1"):
        try:
            return pd.read_csv(io.BytesIO(b), encoding=enc, dtype=str,
                               sep=None, engine="python")
        except Exception:
            continue
    raise ValueError("could not parse CSV")


# --- source loaders -------------------------------------------------------

def toronto_pkg(pkg: str) -> dict:
    return http_json(f"{TOR}/api/3/action/package_show?id={pkg}")["result"]


def toronto_dump(resource_id: str) -> pd.DataFrame:
    b = http_bytes(f"{TOR}/datastore/dump/{resource_id}")
    return read_csv_bytes(b), b


def load_toronto(source_id: str, pkg: str, resource_names: list[str] | None = None):
    meta = toronto_pkg(pkg)
    res = [r for r in meta["resources"] if r.get("datastore_active")]
    if resource_names:
        res = [r for r in res if r["name"] in resource_names]
    frames = []
    for r in (res if resource_names else res[:1]):
        df, b = toronto_dump(r["id"])
        save_raw(source_id, f"{r['id']}.csv", b)
        df["_resource"] = r["name"]
        frames.append(df)
    df = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    info = {
        "landing_url": f"https://open.toronto.ca/dataset/{pkg}/",
        "download_url": ";".join(f"{TOR}/datastore/dump/{r['id']}" for r in res),
        "licence": meta.get("license_title"),
        "update_frequency": meta.get("refresh_rate"),
        "publisher_last_updated": (meta.get("last_refreshed") or "")[:10],
        "publisher": meta.get("owner_division") or "City of Toronto",
        "retired": bool(meta.get("is_retired")),
    }
    return df, info


def load_toronto_211():
    frames, urls = [], []
    for topic in WELLBEING_211:
        pkg = f"wellbeing-youth-{topic}"
        meta = toronto_pkg(pkg)
        r = [x for x in meta["resources"] if x.get("datastore_active")][0]
        df, b = toronto_dump(r["id"])
        save_raw("tor_211_legacy", f"{topic}.csv", b)
        df["topic"] = topic
        frames.append(df)
        urls.append(f"https://open.toronto.ca/dataset/{pkg}/")
    info = {
        "landing_url": urls[0],
        "download_url": f"{len(urls)} Wellbeing Toronto - Youth datasets (CKAN datastore dumps)",
        "licence": "Open Government Licence - Toronto",
        "update_frequency": "Retired (no longer refreshed)",
        "publisher_last_updated": "",
        "publisher": "City of Toronto (SDFA), data from 211 Toronto / Findhelp",
        "retired": True,
    }
    return pd.concat(frames, ignore_index=True), info


def ontario_resource(pkg: str, pick) -> tuple[dict, dict]:
    meta = http_json(f"{ONT}/api/3/action/package_show?id={pkg}")["result"]
    res = [r for r in meta["resources"] if pick(r)]
    if not res:
        raise ValueError(f"no matching resource in {pkg}")
    return meta, res[0]


def load_ontario(source_id: str, pkg: str, pick, header_row: int | None = 0):
    meta, r = ontario_resource(pkg, pick)
    b = http_bytes(r["url"])
    fname = Path(urllib.parse.urlparse(r["url"]).path).name
    save_raw(source_id, fname, b)
    if r.get("format", "").upper() == "CSV" or fname.lower().endswith(".csv"):
        df = read_csv_bytes(b)
    else:
        df = pd.read_excel(io.BytesIO(b), dtype=str, header=header_row)
    info = {
        "landing_url": f"{ONT}/dataset/{pkg}",
        "download_url": r["url"],
        "licence": meta.get("license_title"),
        "update_frequency": meta.get("update_frequency"),
        "publisher_last_updated": (r.get("data_last_updated") or r.get("last_modified") or "")[:10],
        "publisher": "Government of Ontario",
        "retired": False,
    }
    return df, info


def load_tor_sexual_health():
    """Toronto Public Health's list of sexual health clinics (a spreadsheet, one clinic over several rows).
    Kept as published; normalize.py puts each clinic's rows together."""
    meta = toronto_pkg("sexual-health-clinic-locations-hours-and-services")
    r = next(x for x in meta["resources"] if (x.get("format") or "").upper() in ("CSV", "XLSX", "XLS"))
    b = http_bytes(r["url"])
    save_raw("tor_sexual_health", Path(urllib.parse.urlparse(r["url"]).path).name, b)
    df = read_csv_bytes(b) if (r.get("format") or "").upper() == "CSV" else pd.read_excel(io.BytesIO(b), dtype=str)
    df.columns = [re.sub(r"\W+", "_", str(c).strip().lower()).strip("_") or f"col{i}" for i, c in enumerate(df.columns)]
    return df, {"landing_url": f"https://open.toronto.ca/dataset/sexual-health-clinic-locations-hours-and-services/",
                "download_url": r["url"], "licence": meta.get("license_title"), "update_frequency": meta.get("refresh_rate"),
                "publisher_last_updated": (meta.get("last_refreshed") or "")[:10], "publisher": "Toronto Public Health",
                "retired": bool(meta.get("is_retired"))}


def load_adp_vendors():
    """Vendors registered with Ontario's Assistive Devices Program (ADP), where people can get government-funded
    mobility aids, hearing aids and communication aids. One row per vendor location and kind of device."""
    frames, last = [], ""
    for pkg, kind in (("mobility-aid-vendors", "Mobility aids"), ("hearing-device-vendors", "Hearing aids"),
                      ("communication-aid-vendors", "Communication aids")):
        df, info = load_ontario("adp_vendors", pkg, lambda r: (r.get("format") or "").upper() == "CSV")
        df = df.rename(columns=lambda c: str(c).strip().lower().replace(" ", "_").replace("-", "_"))
        df["program_kind"] = kind
        frames.append(df)
        last = max(last, info.get("publisher_last_updated") or "")
        time.sleep(0.5)
    df = pd.concat(frames, ignore_index=True)
    for c in ("telephone", "e_mail"):  # the published file wraps them in links
        if c in df:
            df[c] = df[c].astype(str).str.replace(r"<[^>]+>", "", regex=True).str.strip().replace({"nan": None})
    return df, {"landing_url": f"{ONT}/dataset/mobility-aid-vendors", "download_url": "ADP vendor lists (mobility, hearing, communication)",
                "licence": "Open Government Licence - Ontario", "update_frequency": "As published",
                "publisher_last_updated": last, "publisher": "Ontario Ministry of Health (Assistive Devices Program)",
                "retired": False}


def load_jobbank():
    pkg = "ea639e28-c0fc-48bf-b5dd-b8899bd43072"
    meta = http_json(f"https://open.canada.ca/data/api/3/action/package_show?id={pkg}")["result"]
    en = [r for r in meta["resources"] if "en" in (r.get("language") or [])
          and (r.get("format") or "").upper() == "CSV"]
    months = sorted(en, key=lambda r: r.get("created", ""), reverse=True)[:max(1, ARGS.jobbank_months)]
    latest = months[0]
    frames = []
    for i, r in enumerate(months):
        b = http_bytes(r["url"], 900)
        if i == 0:  # keep only the current month's raw file on disk
            save_raw("fed_jobbank", Path(urllib.parse.urlparse(r["url"]).path).name, b)
        df = clean_cols(read_csv_bytes(b))
        prov_col = next((c for c in df.columns if "province" in c), None)
        if prov_col:
            df = df[df[prov_col].fillna("").str.contains("Ontario|^ON$", case=False, regex=True)]
        df["month"] = re.sub(r"\s*Job Postings.*", "", r.get("name") or "")
        df["is_latest"] = int(i == 0)
        frames.append(df)
        del b
    df = pd.concat(frames, ignore_index=True)
    info = {
        "landing_url": "https://open.canada.ca/data/en/dataset/ea639e28-c0fc-48bf-b5dd-b8899bd43072",
        "download_url": latest["url"],
        "licence": meta.get("license_title"),
        "update_frequency": "Monthly",
        "publisher_last_updated": latest.get("created", "")[:10],
        "publisher": "ESDC - Job Bank",
        "retired": False,
        "notes_extra": f"{len(months)} months to {latest.get('name')} (Ontario only; is_latest=1 marks the current month)",
    }
    return df, info


def is_xlsx(r):
    return (r.get("format") or "").upper() == "XLSX"


CANADA_LOC = re.compile(r"toronto|ontario|canada|mississauga|markham|vaughan|"
                        r"brampton|scarborough|north york|etobicoke|richmond hill|oakville", re.I)
# standing "send us your CV" posts, not openings
NOT_A_JOB = re.compile(r"(?i)talent (?:pool|community|network)|general (?:application|interest)|(?:don'?t|can'?t|didn'?t) "
                       r"see (?:a|the|your) (?:role|job|position)|spontaneous application|open application|future opportunit")
ONTARIO_CA = re.compile(r"\bontario,\s*(?:ca\b|calif\w*)", re.I)  # the city of Ontario, California


RECRUITEE_WORDS = {"fulltime": "Full-time", "parttime": "Part-time", "contract": "Contract", "temporary": "Temporary",
                   "internship": "Internship", "freelance": "Freelance", "student": "Student", "entry_level": "Entry level",
                   "mid_level": "Mid level", "senior_level": "Senior level", "executive": "Executive", "manager": "Manager",
                   "student_college": "Student", "high_school": "High school", "associate_degree": "College diploma",
                   "bachelor_degree": "Bachelor's degree", "master_degree": "Master's degree", "doctorate_degree": "Doctorate",
                   "professional": "Professional degree", "vocational": "Trade or vocational", "certification": "Certificate"}


def _words(code):
    """'fulltime_permanent' -> 'Full-time', 'entry_level' -> 'Entry level'"""
    c = str(code or "").lower()
    if not c or c in ("none", "unspecified", "not_specified", "other"):
        return None
    for k, v in RECRUITEE_WORDS.items():
        if c == k or c.startswith(k + "_"):
            return v
    return c.replace("_", " ").replace("-", " ").capitalize()


def _pay(lo, hi, period, currency="CAD"):
    if str(currency or "CAD").upper() not in ("CAD", "C$", "CA$", ""):
        return {}
    try:
        lo = float(lo) if lo not in (None, "") else None
        hi = float(hi) if hi not in (None, "") else None
    except (TypeError, ValueError):
        return {}
    if not lo and not hi:
        return {}
    per = str(period or "").lower()
    per = ("hour" if "hour" in per else "year" if ("year" in per or "annual" in per or "salary" in per) else
           "month" if "month" in per else "week" if "week" in per else "day" if "day" in per else None)
    per = pay.fix_period(lo, hi, per)
    return {"pay_min": lo, "pay_max": hi, "pay_period": per} if per else {}


def _text_pay(*texts):
    r = pay.pay_from_text("\n".join(str(t) for t in texts if t))
    return {"pay_min": r[0], "pay_max": r[1], "pay_period": r[2]} if r else {}


def _ats_detail(platform: str, token: str, job_id) -> dict:
    """the one posting's own page in the board's API, for the pay it states (Greenhouse and SmartRecruiters
    only give pay there). Canadian postings only, so a few thousand calls a run."""
    try:
        if platform == "greenhouse":
            j = json.loads(http_bytes(f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs/{job_id}?pay_transparency=true", 60))
            for r in j.get("pay_input_ranges") or []:
                if str(r.get("currency_type")).upper() == "CAD":
                    lo, hi = (r.get("min_cents") or 0) / 100, (r.get("max_cents") or 0) / 100
                    got = _pay(lo, hi, pay.guess_period(lo, hi, r.get("title") or ""))
                    if got:
                        return got
            return _text_pay(j.get("content"))
        if platform == "smartrecruiters":
            j = json.loads(http_bytes(f"https://api.smartrecruiters.com/v1/companies/{token}/postings/{job_id}", 60))
            c = j.get("compensation") or {}
            got = _pay(c.get("min"), c.get("max"), c.get("period"), c.get("currency"))
            if got:
                return got
            secs = ((j.get("jobAd") or {}).get("sections") or {})
            return _text_pay(*[(s or {}).get("text") for s in secs.values()])
        if platform == "bamboohr":
            j = (json.loads(http_bytes(f"https://{token}.bamboohr.com/careers/{job_id}/detail", 60)).get("result") or {}) \
                .get("jobOpening") or {}
            got = _text_pay("Salary " + str(j.get("compensation") or "")) if j.get("compensation") else {}
            got = got or _text_pay(html.unescape(re.sub(r"<[^>]+>", " ", j.get("description") or "")))
            return {**got, "posted": j.get("datePosted"),
                    "experience": _words(j.get("minimumExperience")) if j.get("minimumExperience") else None}
    except Exception:
        return {}
    return {}


def _ats_jobs(platform: str, token: str, api_url: str) -> list[dict]:
    """Read one company's public job board (keyless ATS endpoint) and keep Canadian roles,
    with the pay, job type, experience and education the board states."""
    out = []
    if platform == "personio":
        root = ET.fromstring(http_bytes(api_url, 60))
        for p in root.iter("position"):
            offices = [p.findtext("office")] + [o.text for o in p.findall("additionalOffices/office")]
            out.append((p.findtext("name"), "; ".join(o for o in offices if o), None, p.findtext("createdAt"), None,
                        {"job_type": _words(p.findtext("schedule"))}))
        data = {}
    elif platform == "teamtailor":
        root = ET.fromstring(http_bytes(api_url, 60))
        ns = "{https://teamtailor.com/locations}"
        for it in root.iter("item"):
            locs = it.find(f"{ns}locations")
            loc = "; ".join(", ".join(x.strip() for x in l.itertext() if x.strip()) for l in (locs if locs is not None else []))
            try:
                posted = email.utils.parsedate_to_datetime(it.findtext("pubDate")).date().isoformat()
            except Exception:
                posted = None
            rs = (it.findtext("remoteStatus") or "").lower()
            out.append((it.findtext("title"), loc, it.findtext("link"), posted,
                        "remote" if rs == "fully" else "hybrid" if rs == "hybrid" else None,
                        _text_pay(html.unescape(re.sub(r"<[^>]+>", " ", it.findtext("description") or "")))))
        data = {}
    elif platform in ("rippling", "manatal"):
        data, url, n = {"items": []}, api_url, 0
        while url and n < 10:
            page = json.loads(http_bytes(url, 60))
            n += 1
            if platform == "rippling":
                data["items"] += page.get("items") or []
                url = f"{api_url}&page={n}" if n < int(page.get("totalPages") or 1) else None
            else:
                data["items"] += page.get("results") or []
                url = page.get("next")
            if url:
                time.sleep(0.3)
    elif platform == "smartrecruiters":
        data, offset = {"content": []}, 0
        while True:
            page = json.loads(http_bytes(f"{api_url}&offset={offset}", 60))
            data["content"] += page.get("content", [])
            offset += 100
            if offset >= min(int(page.get("totalFound") or 0), 1000):
                break
            time.sleep(0.3)
    else:
        for attempt in range(3):
            try:
                data = json.loads(http_bytes(api_url, 60))
                break
            except urllib.error.HTTPError as e:
                if e.code == 429 and attempt < 2:
                    time.sleep(5 * (attempt + 1))
                    continue
                raise
    if platform == "workable":
        for j in data.get("jobs", []):
            loc = ", ".join(x for x in [j.get("city"), j.get("state"), j.get("country")] if x)
            out.append((j.get("title"), loc, j.get("url"), j.get("published_on"),
                        "remote" if j.get("telecommuting") else None,
                        {"job_type": j.get("employment_type") or None, "experience": j.get("experience") or None,
                         "education": j.get("education") or None}))
    elif platform == "smartrecruiters":
        for j in data.get("content", []):
            l = j.get("location") or {}
            loc = l.get("fullLocation") or ", ".join(x for x in [l.get("city"), l.get("region"), l.get("country")] if x)
            if str(l.get("country")).lower() == "ca" and "canada" not in loc.lower():
                loc += ", Canada"
            out.append((j.get("name"), loc, f"https://jobs.smartrecruiters.com/{token}/{j.get('id')}",
                        j.get("releasedDate"), "remote" if l.get("remote") else ("hybrid" if l.get("hybrid") else None),
                        {"job_type": (j.get("typeOfEmployment") or {}).get("label"),
                         "experience": (j.get("experienceLevel") or {}).get("label"), "_detail": j.get("id")}))
    elif platform == "greenhouse":
        for j in data.get("jobs", []):
            out.append((j.get("title"), (j.get("location") or {}).get("name"), j.get("absolute_url"),
                        j.get("updated_at"), None, {"_detail": j.get("id")}))
    elif platform == "lever":
        for j in data if isinstance(data, list) else []:
            c = j.get("categories") or {}
            s = j.get("salaryRange") or {}
            got = _pay(s.get("min"), s.get("max"), s.get("interval"), s.get("currency")) if s else {}
            if not got:
                lists = " ".join(str(x.get("content") or "") for x in j.get("lists") or [])
                got = _text_pay(j.get("descriptionPlain"), lists, j.get("additionalPlain"))
            out.append((j.get("text"), c.get("location"), j.get("hostedUrl"),
                        dt.datetime.fromtimestamp(j.get("createdAt", 0) / 1000).isoformat()[:10],
                        j.get("workplaceType"), {"job_type": c.get("commitment"), **got}))
    elif platform == "ashby":
        for j in data.get("jobs", []):
            comp = j.get("compensation") or {}
            got = {}
            for part in comp.get("summaryComponents") or []:
                if str(part.get("compensationType")).lower() in ("salary", "hourly", "base"):
                    got = _pay(part.get("minValue"), part.get("maxValue"), part.get("interval"), part.get("currencyCode"))
                    if got:
                        break
            if not got:
                got = _text_pay("Salary " + str(comp.get("scrapeableCompensationSalarySummary") or "")) \
                    if "US" not in str(comp.get("scrapeableCompensationSalarySummary") or "") else {}
            out.append((j.get("title"), j.get("location"), j.get("jobUrl"), j.get("publishedAt"),
                        j.get("workplaceType"), {"job_type": _words(j.get("employmentType")), **got}))
    elif platform == "recruitee":
        for j in data.get("offers", []):
            s = j.get("salary") or {}
            got = _pay(s.get("min"), s.get("max"), s.get("period"), s.get("currency")) or _text_pay(j.get("description"), j.get("requirements"))
            out.append((j.get("title"), j.get("location") or j.get("city"), j.get("careers_url"),
                        j.get("published_at") or j.get("created_at"), "remote" if j.get("remote") else None,
                        {"job_type": _words(j.get("employment_type_code")), "experience": _words(j.get("experience_code")),
                         "education": _words(j.get("education_code")), **got}))
    elif platform == "bamboohr":
        for j in data.get("result") or []:
            a, l = j.get("atsLocation") or {}, j.get("location") or {}
            loc = ", ".join(x for x in [a.get("city") or l.get("city"), a.get("province") or a.get("state") or l.get("state"),
                                        a.get("country")] if x)
            out.append((j.get("jobOpeningName"), loc, f"https://{token}.bamboohr.com/careers/{j.get('id')}", None,
                        "remote" if j.get("isRemote") or str(j.get("locationType")) == "1" else
                        "hybrid" if str(j.get("locationType")) == "2" else None,
                        {"job_type": j.get("employmentStatusLabel") or None, "_detail": j.get("id")}))
    elif platform == "breezy":
        for j in data if isinstance(data, list) else []:
            locs = j.get("locations") or [j.get("location") or {}]
            loc = "; ".join(", ".join(x for x in [l.get("city"), (l.get("state") or {}).get("name"),
                                                  (l.get("country") or {}).get("name")] if x) or l.get("name") or ""
                            for l in locs)
            remote = any(l.get("is_remote") for l in locs)
            out.append((j.get("name"), loc, j.get("url"), j.get("published_date"), "remote" if remote else None,
                        {"job_type": (j.get("type") or {}).get("name"), **_text_pay("Salary " + str(j.get("salary") or ""))}))
    elif platform == "pinpointhq":
        for j in data.get("data") or []:
            l = j.get("location") or {}
            loc = ", ".join(x for x in [l.get("city"), l.get("province")] if x) or l.get("name") or ""
            got = _pay(j.get("compensation_minimum"), j.get("compensation_maximum"), j.get("compensation_frequency"),
                       j.get("compensation_currency")) if j.get("compensation_visible") else {}
            out.append((j.get("title"), loc, j.get("url"), None, j.get("workplace_type"),
                        {"job_type": j.get("employment_type_text"), **got}))
    elif platform == "rippling":
        for j in data.get("items") or []:
            locs = j.get("locations") or []
            loc = "; ".join(", ".join(x for x in [l.get("city"), l.get("state"), l.get("country")] if x) or l.get("name") or ""
                            for l in locs)
            kinds = {str(l.get("workplaceType") or "").lower() for l in locs}
            out.append((re.split(r"\s+\|\s+", j.get("name") or "")[0], loc, j.get("url"), None,
                        "remote" if kinds == {"remote"} else "hybrid" if "hybrid" in kinds else None, {}))
    elif platform == "manatal":
        for j in data.get("items") or []:
            loc = j.get("location_display") or ", ".join(x for x in [j.get("city"), j.get("state"), j.get("country")] if x)
            got = _pay(j.get("salary_min"), j.get("salary_max"), j.get("pay_rate") or j.get("salary_period"),
                       j.get("currency")) if j.get("is_salary_visible") else {}
            out.append((j.get("position_name"), loc, f"https://www.careers-page.com/{token}/job/{j.get('hash')}",
                        j.get("created_at") or j.get("updated_at"), "remote" if j.get("is_remote") else None,
                        {"job_type": _words(j.get("contract_details")),
                         **(got or _text_pay(html.unescape(re.sub(r"<[^>]+>", " ", j.get("description") or ""))))}))
    rows = []
    for title, loc, url, posted, mode, extra in out:
        title = re.sub(r"\s+", " ", str(title or "")).strip()
        if not title or NOT_A_JOB.search(title):
            continue
        place = ONTARIO_CA.sub("", str(loc or ""))
        if place and (CANADA_LOC.search(place) or re.search(r"\bON\b", place)):
            extra = dict(extra)
            jid = extra.pop("_detail", None)
            if jid and (platform == "bamboohr" or (not extra.get("pay_min") and not extra.get("pay_max"))):
                time.sleep(0.15)
                extra.update(_ats_detail(platform, token, jid))
            posted = extra.pop("posted", None) or posted
            rows.append(dict(platform=platform, company_token=token, title=title, location=loc,
                             url=url, posted=str(posted)[:10] if posted else None, work_mode=mode,
                             is_toronto=int(bool(re.search(r"toronto", str(loc), re.I))),
                             job_type=extra.get("job_type"), experience=extra.get("experience"),
                             education=extra.get("education"), pay_min=extra.get("pay_min"),
                             pay_max=extra.get("pay_max"), pay_period=extra.get("pay_period")))
    return rows


def _ats_company(platform: str, token: str):
    """the employer's own name for a job board ('sodexocanadaltd' -> 'Sodexo Canada'), from the board itself"""
    def page_title(url):
        t = http_bytes(url, 60).decode("utf-8", "replace")
        m = re.search(r'<meta property="og:site_name" content="([^"]+)"', t) if platform == "bamboohr" else \
            re.search(r"<title[^>]*>(.*?)</title>", t, re.S | re.I)
        return html.unescape(re.sub(r"\s+", " ", m.group(1))).strip(" -|") if m else None
    try:
        if platform == "greenhouse":
            return json.loads(http_bytes(f"https://boards-api.greenhouse.io/v1/boards/{token}", 60)).get("name")
        if platform == "workable":
            return json.loads(http_bytes(_ats_api_url(platform, token), 60)).get("name")
        if platform == "recruitee":
            offers = json.loads(http_bytes(_ats_api_url(platform, token), 60)).get("offers") or []
            return offers[0].get("company_name") if offers else None
        if platform == "smartrecruiters":
            c = json.loads(http_bytes(f"https://api.smartrecruiters.com/v1/companies/{token}/postings?limit=1", 60))
            return ((c.get("content") or [{}])[0].get("company") or {}).get("name")
        if platform == "breezy":
            jobs = json.loads(http_bytes(_ats_api_url(platform, token), 60))
            return ((jobs[0] if jobs else {}).get("company") or {}).get("name")
        if platform == "teamtailor":
            return (ET.fromstring(http_bytes(_ats_api_url(platform, token), 60)).findtext("channel/title") or "").strip() or None
        if platform in ("lever", "ashby", "bamboohr", "pinpointhq", "rippling", "manatal"):
            t = page_title({"lever": f"https://jobs.lever.co/{token}", "ashby": f"https://jobs.ashbyhq.com/{token}",
                            "bamboohr": f"https://{token}.bamboohr.com/careers", "pinpointhq": f"https://{token}.pinpointhq.com",
                            "rippling": f"https://ats.rippling.com/{token}/jobs",
                            "manatal": f"https://www.careers-page.com/{token}"}[platform])
            if not t:
                return None
            t = re.split(r"\s+[|–—]\s+|\s+-\s+", t)[0]  # "EQ Bank | Canada's Challenger Bank" -> "EQ Bank"
            t = re.sub(r"(?i)^(?:jobs|careers|current openings)\s+(?:at|@)\s+|\s+(?:jobs|careers|job board)$", "", t).strip()
            t = re.sub(r"(?i)\s+(?:careers?|jobs|career page|job openings)$", "", t).strip()
            return None if t.lower() in ("jobs", "careers", "lever", "ashby", "bamboohr", "pinpoint", "rippling", "manatal",
                                         "careers page", "") else t
    except Exception:
        return None
    return None


def fill_ats_names(boards) -> int:
    """look up the names of boards not looked up before; kept in ats_company_names so later runs skip them"""
    with sqlite3.connect(DB, timeout=120) as c:
        c.execute("create table if not exists ats_company_names(platform TEXT, token TEXT, name TEXT, fetched_at TEXT, "
                  "primary key(platform, token))")
        done = {(p, t) for p, t in c.execute("select platform, token from ats_company_names")}
    todo = sorted(set(boards) - done)

    def work(pt):
        time.sleep(0.2)
        return pt, _ats_company(*pt)

    with ThreadPoolExecutor(max_workers=4) as ex:
        found = list(ex.map(work, todo))
    with sqlite3.connect(DB, timeout=120) as c:
        c.executemany("insert or replace into ats_company_names values(?,?,?,?)",
                      [(p, t, n, NOW) for (p, t), n in found])
    return sum(1 for _, n in found if n)


def load_ats_boards():
    """Company career boards read via each ATS's keyless public API.

    Default: the 700 largest boards listed in gilmetdinov/ats-job-boards (MIT), all 7 platforms.
    --ats-full: also every board marked live in datascry/openroles' tenant lists
    (data CC BY-SA 4.0; used only to discover board tokens), on every platform we can read.
    --ats-known: only the boards that had Canadian roles last time. --ats-add bamboohr,breezy: those, plus every
    live board on the named platforms. Requests to one platform are spaced out, and a platform that answers
    'too many requests' three times running is left alone for the rest of the run."""
    lst = "https://raw.githubusercontent.com/gilmetdinov/ats-job-boards/main/data/all.csv"
    b = http_bytes(lst)
    save_raw("ats_boards", "all.csv", b)
    seed = read_csv_bytes(b)
    boards = {(r.platform.lower(), r.token) for r in seed.itertuples()}
    note = f"{len(boards)} seed boards (gilmetdinov/ats-job-boards)"
    if ARGS.ats_known or ARGS.ats_add:  # only the boards that had Canadian roles last time
        with sqlite3.connect(DB) as c:
            known = {(p, t) for p, t in c.execute("select distinct platform, company_token from raw_ats_boards")} \
                if c.execute("select 1 from sqlite_master where name='raw_ats_boards'").fetchone() else set()
        if known:
            boards = known
            note = f"{len(known)} boards that had Canadian roles in the last crawl"
    add = ["greenhouse", "lever", "ashby", "recruitee", "workable", "smartrecruiters"] + ATS_MORE if ARGS.ats_full else \
        [x.strip().lower() for x in (ARGS.ats_add or "").split(",") if x.strip()]
    if add:
        extra = 0
        for plat in add:
            t = http_bytes(f"https://raw.githubusercontent.com/datascry/openroles/main/data/tenants/{plat}.json")
            save_raw("ats_boards", f"openroles_tenants_{plat}.json", t)
            for x in json.loads(t):
                if x.get("status") == "live" and (plat, x["slug"]) not in boards:
                    boards.add((plat, x["slug"]))
                    extra += 1
        note += f" + {extra} live boards on {', '.join(add)} from openroles tenant lists (CC BY-SA 4.0, token discovery only)"
    # take turns between platforms, so no one platform gets a long burst of requests
    by = {}
    for pt in sorted(boards):
        by.setdefault(pt[0], []).append(pt)
    boards = [pt for group in itertools.zip_longest(*by.values()) for pt in group if pt]
    rows, failed, done = [], 0, 0
    workers = 6 if add else 4
    gap = {"workable": 1.0}  # least seconds between two requests to one platform
    last, locks, refused = {}, {p: threading.Lock() for p in by}, {}

    def work(pt):
        plat, token = pt
        if refused.get(plat, 0) >= 3:  # the platform asked us to slow down three times: leave it for this run
            return None
        with locks[plat]:
            wait = last.get(plat, 0) + gap.get(plat, 0.3) - time.time()
            if wait > 0:
                time.sleep(wait)
            last[plat] = time.time()
        try:
            res = _ats_jobs(plat, token, _ats_api_url(plat, token))
            refused[plat] = 0
            return res
        except urllib.error.HTTPError as e:
            if e.code == 429:
                refused[plat] = refused.get(plat, 0) + 1
            return None
        except Exception:
            return None

    with ThreadPoolExecutor(max_workers=workers) as ex:
        for res in ex.map(work, boards):
            done += 1
            if res is None:
                failed += 1
            else:
                rows.extend(res)
            if done % 500 == 0:
                print(f"   ats: {done}/{len(boards)} boards, {len(rows)} Canadian roles", flush=True)
    stopped = [p for p, n in refused.items() if n >= 3]
    if stopped:
        note += f"; stopped early on {', '.join(stopped)} (asked to slow down)"
        print(f"   ats: stopped early on {', '.join(stopped)}: the platform asked us to slow down", flush=True)
    df = pd.DataFrame(rows)
    if len(df):  # keep the crawl on disk first: hours of requests should not hang on the steps after it
        save_raw("ats_boards", "crawl_rows.csv", df.to_csv(index=False).encode("utf-8"))
        try:
            named = fill_ats_names({(p, t) for p, t in zip(df.platform, df.company_token)})
            print(f"   ats: {named} employer names looked up", flush=True)
        except Exception as e:
            print(f"   ats: employer names not looked up this time ({type(e).__name__}: {e})", flush=True)
    info = {
        "landing_url": "https://github.com/gilmetdinov/ats-job-boards",
        "download_url": f"{len(boards)} boards via the public job-board APIs of " + ", ".join(sorted(by)),
        "licence": "Board lists: MIT (gilmetdinov), CC BY-SA 4.0 (openroles tenants); postings are each employer's public job board",
        "update_frequency": "Live (on each run)",
        "publisher_last_updated": NOW[:10],
        "publisher": "Employers' ATS job boards",
        "retired": False,
        "notes_extra": f"{note}; {failed} failed; kept Canadian locations only",
    }
    return df, info


def load_freehire_counts():
    """Aggregate counts only: freehire's keyless tier is for personal/non-commercial use,
    and showing postings in a product needs a paid API plan."""
    b = http_bytes("https://freehire.me/api/v1/jobs/facets?cities=Toronto")
    save_raw("freehire_toronto", "facets_toronto.json", b)
    d = json.loads(b)["data"]
    rows = [dict(facet="total", value="Toronto", count=d.get("total"))]
    for facet in ["category", "company_type", "education_level", "company_size", "domains"]:
        for v, c in (d.get("facets", {}).get(facet) or {}).items():
            rows.append(dict(facet=facet, value=v, count=c))
    info = {
        "landing_url": "https://freehire.me/docs/api",
        "download_url": "https://freehire.me/api/v1/jobs/facets?cities=Toronto",
        "licence": "Code MIT; data: keyless use personal/non-commercial only; product use needs API plan ($39/mo from Dec 2026)",
        "update_frequency": "Live",
        "publisher_last_updated": NOW[:10],
        "publisher": "freehire.me (strelov1/freehire)",
        "retired": False,
        "notes_extra": "Counts only - no postings stored",
    }
    return pd.DataFrame(rows), info


# --- run options, keys, small helpers ------------------------------------

class SkipSource(Exception):
    """A source deliberately not collected on this run (e.g. no API key, or opt-in only)."""


ARGS = argparse.Namespace(ats_full=False, ats_known=False, ats_add=None, jobbank_months=6, include_211=False)
TORONTO_CITIES = {"toronto", "north york", "scarborough", "etobicoke", "east york", "york"}


def env(name: str) -> str | None:
    """Read a setting from the environment, else from a local .env file (KEY=value lines)."""
    if os.environ.get(name):
        return os.environ[name]
    p = ROOT / ".env"
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            k, sep, v = line.partition("=")
            if sep and k.strip() == name and not k.strip().startswith("#"):
                return v.strip().strip('"').strip("'") or None
    return None


def http_post(url: str, data, headers: dict | None = None, timeout: int = 60) -> bytes:
    body = data if isinstance(data, bytes) else urllib.parse.urlencode(data).encode()
    req = urllib.request.Request(url, data=body, headers={**UA, **(headers or {})}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def page_lines(b: bytes) -> list[str]:
    t = b.decode("utf-8", "replace")
    t = re.sub(r"(?is)<(script|style|svg|noscript|nav|footer|header).*?</\1>", "", t)
    t = html.unescape(re.sub(r"<[^>]+>", "\n", t))
    return [re.sub(r"\s+", " ", x).strip() for x in t.split("\n") if x.strip()]


def strip_tags(s) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", str(s or "")))).strip()


def info_for(landing, download, licence, freq, publisher, notes=""):
    return {"landing_url": landing, "download_url": download, "licence": licence,
            "update_frequency": freq, "publisher_last_updated": NOW[:10], "publisher": publisher,
            "retired": False, "notes_extra": notes}


# --- food -------------------------------------------------------------------

def load_dailybread():
    page = http_bytes("https://www.dailybread.ca/?p=30130")
    m = re.search(rb'src="([^"]*shortcode-map-ajax\.php[^"]*)"', page)
    if not m:
        raise ValueError("Daily Bread map script not found")
    url = html.unescape(m.group(1).decode())
    js = http_bytes(url).decode("utf-8", "replace")
    save_raw("food_dailybread", "map.js", js.encode("utf-8"))
    i = js.find("shortcodemap__mapfn2({") + len("shortcodemap__mapfn2(")
    obj, _ = json.JSONDecoder().raw_decode(js[i:])
    rows = [dict(name=strip_tags(r.get("cname")), address=r.get("caddress"), city=r.get("ccity"),
                 postal_code=r.get("cpostalcode"), hours=strip_tags(r.get("cmoreinfo")),
                 closed_note=strip_tags(r.get("lisclosed")), website=r.get("curl") or None,
                 latitude=r.get("flat"), longitude=r.get("flng"), source_ref=r.get("nid"))
            for r in obj.get("aall", [])]
    return pd.DataFrame(rows), info_for(
        "https://www.dailybread.ca/need-food/", url, "Public locator data (Daily Bread Food Bank); attribute; not an open licence",
        "Live (on each run)", "Daily Bread Food Bank", "Read from the public 'Find a Food Bank' map")


def load_feedontario():
    b = http_post("https://feedontario.ca/wp-admin/admin-ajax.php",
                  {"action": "csl_ajax_onload", "lat": "43.6532", "lng": "-79.3832", "radius": "3000",
                   "options[initial_results_returned]": "2000"})
    save_raw("food_feedontario", "locations.json", b)
    rows = json.loads(b).get("response", [])
    keep = ["id", "name", "address", "address2", "city", "state", "zip", "lat", "lng", "phone", "email",
            "url", "hours", "description"]
    df = pd.DataFrame([{k: (strip_tags(r.get(k)) if k in ("hours", "description") else r.get(k)) for k in keep} for r in rows])
    return df, info_for("https://feedontario.ca/find-a-food-bank/", "admin-ajax.php?action=csl_ajax_onload",
                        "Public locator data (Feed Ontario); attribute; not an open licence", "Live (on each run)",
                        "Feed Ontario", "Ontario-wide member food banks; some coordinates are approximate")


def load_nyh_agencies():
    b = http_bytes("https://northyorkharvest.com/programs/agency-network/our-agencies/")
    save_raw("food_nyh_agencies", "our-agencies.html", b)
    L = page_lines(b)
    i = L.index("North York Harvest Member Agencies") + 1
    names = []
    for x in L[i:]:
        if len(x) > 110 or re.search(r"(?i)donate|subscribe|newsletter|copyright|©|contact us|follow us|charitable", x):
            break
        names.append(x)
    return pd.DataFrame({"name": names}), info_for(
        "https://northyorkharvest.com/programs/agency-network/our-agencies/", "HTML page",
        "Public web page (North York Harvest Food Bank)", "Live (on each run)", "North York Harvest Food Bank",
        "Member agency names only (no addresses or hours on the page)")


# --- legal, government offices --------------------------------------------

POSTAL = re.compile(r"\b[A-Z]\d[A-Z] ?\d[A-Z]\d\b")
PHONE = re.compile(r"\b\d{3}-\d{3}-\d{4}\b")


def load_cleo_legal():
    url = "https://www.cleo.on.ca/en/publications/ontario/toronto-and-area"
    b = http_bytes(url)
    save_raw("legal_cleo_toronto", "toronto-and-area.html", b)
    L = page_lines(b)
    rows, region = [], ""
    namey = re.compile(r"(?i)legal|clinic|clasp|aide juridique|law|justice|services")
    for k, x in enumerate(L):
        if re.fullmatch(r"(Central|East|West|North|South)[A-Za-z ]*:", x):
            region = x.rstrip(":")
        if POSTAL.search(x) and not PHONE.search(x):
            back = [L[j] for j in range(k - 1, max(k - 5, -1), -1)]
            name = next((y for y in back if namey.search(y) and not y.startswith("Services provided")
                         and not y.endswith(",") and not POSTAL.search(y) and not PHONE.search(y)), back[0] if back else "")
            extra = [y for y in back if y != name and not y.startswith("Services provided")
                     and back.index(y) < back.index(name)] if name in back else []
            nxt = L[k + 1:k + 6]
            phone = next((y for y in nxt if PHONE.search(y)), None)
            site = next((y for y in nxt if re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}(/[^\s]*)?", y)), None)
            rows.append(dict(name=name, region=region, address=", ".join([y.rstrip(", ") for y in reversed(extra)] + [x]),
                             postal_code=POSTAL.search(x).group(0), phone=phone, website=site))
    df = pd.DataFrame(rows).drop_duplicates(subset=["name", "address"])
    return df, info_for(url, url, "CLEO publication (Community Legal Education Ontario); attribute",
                        "As published", "CLEO", "Community legal clinics serving Toronto")


def load_serviceontario():
    base = "https://www.ontario.ca/locations/serviceontario/assets/page-data"
    b = http_bytes(f"{base}/locations/serviceontario/all-locations/page-data.json")
    save_raw("gov_serviceontario", "all-locations.json", b)
    locs = json.loads(b)["result"]["pageContext"]["locations"]
    rows = []
    for l in locs:
        svc = [s.get("title") or s.get("name") if isinstance(s, dict) else str(s) for s in l.get("services") or []]
        rows.append(dict(id=l.get("id"), name=l.get("name"), city=l.get("city"), street=l.get("street"),
                         unit=l.get("unit"), latitude=l.get("lat"), longitude=l.get("lng"),
                         url="https://www.ontario.ca" + (l.get("url") or ""), location_type=l.get("location_type"),
                         service_count=len(svc), services="; ".join(x for x in svc if x)[:3000]))
    for r in rows:  # detail pages for Toronto offices only (crawl-delay 1s)
        if str(r["city"]).strip().lower() in TORONTO_CITIES:
            time.sleep(1.1)
            try:
                d = json.loads(http_bytes(f"{base}{r['url'].replace('https://www.ontario.ca', '')}/page-data.json"))
                loc = d["result"]["pageContext"]["location"]
                r.update(phone=loc.get("phone_number"), postal_code=loc.get("postal_code"),
                         french_services=loc.get("french_services"), accessible=loc.get("is_accessible"),
                         wait_time_note=strip_tags(loc.get("wait_times")) if loc.get("show_wait_times") == "T" else None)
            except Exception:
                pass
    return pd.DataFrame(rows), info_for(
        "https://www.ontario.ca/locations/serviceontario/all-locations", "Locator page-data JSON",
        "Government of Ontario website content (Crown copyright; reuse with attribution)", "Live (on each run)",
        "ServiceOntario", "All Ontario offices; phone, accessibility for Toronto offices")


def load_service_canada():
    b = http_post("https://offices.service.canada.ca/en/Search",
                  {"address": "Toronto, ON", "originLat": "43.6532", "originLong": "-79.3832", "ForceResultsCount": "60"})
    save_raw("gov_service_canada", "search-toronto.html", b)
    L = page_lines(b)
    rows = []
    for k, x in enumerate(L):
        if re.search(r"Service Canada Centre|Passport", x) and " - " in x and len(x) < 140:
            nxt = []
            for y in L[k + 1:k + 8]:
                if re.search(r"Service Canada Centre|Passport", y) and " - " in y:
                    break
                nxt.append(y)
            addr = next((y for y in nxt if not y.startswith("Hours") and re.search(r"\d", y)), None)
            hours = next((y.replace("Hours of service:", "").strip() for y in nxt if y.startswith("Hours")), None)
            rows.append(dict(name=re.sub(r"\s+", " ", x), address=addr, hours=hours,
                             city=x.split(" - ")[0].strip()))
    df = pd.DataFrame(rows).drop_duplicates(subset=["name"])
    return df, info_for("https://offices.service.canada.ca/en", "POST /en/Search (Toronto, 60 nearest)",
                        "Government of Canada website content (reuse with attribution)", "Live (on each run)",
                        "Service Canada (ESDC)", "60 offices nearest downtown Toronto; EI, CPP/OAS, SIN, passports")


# --- StatCan open databases ---------------------------------------------------

def _statcan_zip(source_id: str, package: str, name_hint: str, province_cols=("province", "prov_terr")):
    meta = http_json(f"https://open.canada.ca/data/api/3/action/package_show?id={package}")["result"]
    res = [r for r in meta["resources"] if r.get("url", "").lower().endswith(".zip")
           and name_hint.lower() in r.get("url", "").lower()]
    if not res:
        raise ValueError(f"no {name_hint} zip in {package}")
    url = sorted(res, key=lambda r: r.get("url"))[-1]["url"]
    b = http_bytes(url, 300)
    save_raw(source_id, Path(urllib.parse.urlparse(url).path).name, b)
    with zipfile.ZipFile(io.BytesIO(b)) as z:
        csvs = [n for n in z.namelist() if n.lower().endswith(".csv")]
        df = read_csv_bytes(z.read(sorted(csvs, key=lambda n: -z.getinfo(n).file_size)[0]))
    df = clean_cols(df)
    pc = next((c for c in province_cols if c in df.columns), None)
    if pc:
        df = df[df[pc].fillna("").str.upper().isin(["ON", "ONTARIO", "35"])]
    return df, url, meta


def load_odhf():
    df, url, meta = _statcan_zip("health_odhf", "543fe07a-fd79-40e9-a829-ccd697526765", "odhf")
    return df, {**info_for("https://www.statcan.gc.ca/en/lode/databases/odhf", url, "Open Government Licence - Canada",
                           "Irregular (v1.1, Aug 2020)", "Statistics Canada", "Ontario rows; hospitals, ambulatory care, nursing/residential care"),
                "publisher_last_updated": "2020-08-07"}


def load_odef():
    df, url, meta = _statcan_zip("edu_odef", "4dd64c98-b12a-49c7-be29-21c77d22b675", "odef")
    return df, {**info_for("https://www.statcan.gc.ca/en/lode/databases/odef", url, "Open Government Licence - Canada",
                           "Irregular", "Statistics Canada", "Ontario rows; schools, colleges, universities"),
                "publisher_last_updated": (meta.get("metadata_modified") or "")[:10]}


# --- jobs -------------------------------------------------------------------------

def load_city_jobs():
    rows, start, total = [], 0, None
    while True:
        b = http_bytes(f"https://jobs.toronto.ca/jobsatcity/search/?q=&startrow={start}").decode("utf-8", "replace")
        if total is None:
            m = re.search(r"Showing \d+ to \d+ of (\d+) Jobs", b)
            total = int(m.group(1)) if m else 0
        tiles = re.findall(r'(<li class="job-tile.*?</li>)', b, re.S)
        if not tiles:
            break
        for t in tiles:
            url = re.search(r'data-url="([^"]+)"', t)
            L = page_lines(t.encode())
            d = {L[i]: L[i + 1] for i in range(len(L) - 1) if L[i] in ("Job Title", "Job Stream", "Position Type", "Posting Date", "Location")}
            rows.append(dict(title=d.get("Job Title"), job_stream=d.get("Job Stream"), position_type=d.get("Position Type"),
                             date=d.get("Posting Date"), location=d.get("Location") or "Toronto, ON",
                             url="https://jobs.toronto.ca" + url.group(1) if url else None,
                             job_id=re.search(r"/(\d+)/", url.group(1)).group(1) if url else None))
        start += 25
        if start >= total:
            break
        time.sleep(1)
    df = pd.DataFrame(rows).drop_duplicates(subset=["job_id"])
    return df, info_for("https://jobs.toronto.ca/jobsatcity/", "jobs.toronto.ca search pages", "Public job postings (City of Toronto)",
                        "Live (on each run)", "City of Toronto", f"{total} open postings listed")


def _ats_api_url(platform: str, token: str) -> str:
    return {
        "greenhouse": f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs",
        "lever": f"https://api.lever.co/v0/postings/{token}?mode=json",
        "ashby": f"https://api.ashbyhq.com/posting-api/job-board/{token}?includeCompensation=true",
        "recruitee": f"https://{token}.recruitee.com/api/offers/",
        "workable": f"https://apply.workable.com/api/v1/widget/accounts/{token}",
        "smartrecruiters": f"https://api.smartrecruiters.com/v1/companies/{token}/postings?limit=100",
        "personio": f"https://{token}.jobs.personio.de/xml?language=en",
        "bamboohr": f"https://{token}.bamboohr.com/careers/list",
        "breezy": f"https://{token}.breezy.hr/json",
        "pinpointhq": f"https://{token}.pinpointhq.com/postings.json",
        "rippling": f"https://ats.rippling.com/api/v2/board/{token}/jobs?pageSize=100",
        "manatal": f"https://api.manatal.com/open/v3/career-page/{token}/jobs/",
        "teamtailor": f"https://{token}.teamtailor.com/jobs.rss",
    }[platform]


# boards on these platforms come only from the openroles tenant lists (the seed list has none)
ATS_MORE = ["bamboohr", "breezy", "pinpointhq", "rippling", "manatal", "teamtailor"]


def load_adzuna():
    aid, akey = env("ADZUNA_APP_ID"), env("ADZUNA_APP_KEY")
    if not (aid and akey):
        raise SkipSource("no key: set ADZUNA_APP_ID and ADZUNA_APP_KEY in .env (free at developer.adzuna.com)")
    # The testing plan allows 25 calls in total: cache every page and reuse it unless ADZUNA_REFRESH=1.
    cache = RAW / "adzuna_toronto" / "results.json"
    if cache.exists() and env("ADZUNA_REFRESH") != "1":
        pages = json.loads(cache.read_text(encoding="utf-8"))
        note = f"cached {len(pages)} pages from {dt.datetime.fromtimestamp(cache.stat().st_mtime):%Y-%m-%d %H:%M} (no API calls)"
    else:
        pages, calls = [], 0
        for p in range(1, int(env("ADZUNA_MAX_PAGES") or 10) + 1):
            q = urllib.parse.urlencode({"app_id": aid, "app_key": akey, "where": "Toronto, Ontario", "sort_by": "date",
                                        "results_per_page": 50, "content-type": "application/json"})
            try:
                calls += 1
                res = json.loads(http_bytes(f"https://api.adzuna.com/v1/api/jobs/ca/search/{p}?{q}")).get("results", [])
            except Exception as e:  # stop on the first error: never retry and burn calls
                print(f"   adzuna: stopped after {calls} calls ({type(e).__name__})", flush=True)
                break
            if not res:
                break
            pages.append(res)
            time.sleep(1.5)
        if pages:
            save_raw("adzuna_toronto", "results.json", json.dumps(pages).encode("utf-8"))
        note = f"{calls} API calls used this run"
    rows = []
    for res in pages:
        for r in res:
            rows.append(dict(id=r.get("id"), title=strip_tags(r.get("title")), company=(r.get("company") or {}).get("display_name"),
                             location=(r.get("location") or {}).get("display_name"), category=(r.get("category") or {}).get("label"),
                             created=r.get("created"), salary_min=r.get("salary_min"), salary_max=r.get("salary_max"),
                             contract_time=r.get("contract_time"), url=r.get("redirect_url"),
                             latitude=r.get("latitude"), longitude=r.get("longitude")))
    return pd.DataFrame(rows), info_for("https://developer.adzuna.com/", "api.adzuna.com/v1/api/jobs/ca/search",
                                        "Adzuna API terms (attribution 'Jobs by Adzuna'; commercial use needs licence)",
                                        "Cached; refresh with ADZUNA_REFRESH=1", "Adzuna",
                                        f"Toronto, newest first, up to ADZUNA_MAX_PAGES x 50; {note}")


def load_on_child_care():
    """Ontario's monthly list of licensed child care centres and home child care agencies (all of Ontario)."""
    meta = http_json(f"{ONT}/api/3/action/package_show?id=licensed-child-care-facilities-in-ontario")["result"]
    files = [r for r in meta["resources"] if "child_care_facilities_open_data" in (r.get("url") or "")]
    if not files:
        raise SkipSource("no data file found on the dataset page")
    r = max(files, key=lambda r: r.get("created") or "")
    b = http_bytes(r["url"])
    save_raw("on_child_care", Path(urllib.parse.urlparse(r["url"]).path).name, b)
    df = pd.read_excel(io.BytesIO(b), dtype=str)
    return df, {"landing_url": f"{ONT}/dataset/licensed-child-care-facilities-in-ontario", "download_url": r["url"],
                "licence": meta.get("license_title"), "update_frequency": meta.get("update_frequency") or "Monthly",
                "publisher_last_updated": (r.get("created") or "")[:10], "publisher": "Ontario Ministry of Education",
                "retired": False}


CRA_CATEGORIES = {  # CRA charity category codes (List of charities, codes list)
    "0001": "Relief of poverty", "0002": "Foundation (poverty)", "0010": "Teaching institution", "0011": "Support of schools",
    "0012": "Education in the arts", "0013": "Education", "0014": "Research", "0015": "Foundation (education)",
    "0030": "Christianity", "0040": "Islam", "0050": "Judaism", "0060": "Other religions", "0070": "Support of religion",
    "0080": "Ecumenical and inter-faith", "0090": "Foundation (religion)", "0100": "Core health care",
    "0110": "Supportive health care", "0120": "Protective health care", "0130": "Health care products",
    "0140": "Complementary or alternative health care", "0150": "Relief of the aged", "0155": "Upholding human rights",
    "0160": "Community resource", "0170": "Environment", "0175": "Agriculture", "0180": "Animal welfare", "0190": "Arts",
    "0200": "Public amenities", "0210": "Foundation (other)", "0214": "Amateur athletic association",
    "0215": "National arts service organization"}


def load_cra_charities():
    """Registered charities in Ontario from the CRA's yearly List of charities (open data): name, category, address,
    website and the charity's own description of its programs (T3010). Used to describe the agencies in the directory."""
    pk = http_json("https://open.canada.ca/data/api/action/package_search?q=title:%22List%20of%20charities%22"
                   "&rows=10&sort=metadata_modified%20desc")["result"]["results"]
    pk = max(pk, key=lambda p: (re.search(r"(20\d\d)", json.dumps(p.get("title"))) or [None, "0"])[1])
    year = re.search(r"(20\d\d)", json.dumps(pk.get("title"))).group(1)
    url = {}
    for r in pk["resources"]:
        u = r.get("url") or ""
        for key in ("ident_", "new_ongoing_programs_", "weburl_"):
            if key in u and u.endswith(".csv"):
                url[key] = u if u.startswith("http") else "https://open.canada.ca" + u
    if len(url) < 3:
        raise SkipSource("List of charities files not found")
    frames = {}
    for key, u in url.items():
        b = http_bytes(u)
        save_raw("cra_charities", Path(urllib.parse.urlparse(u).path).name, b)
        frames[key] = pd.read_csv(io.BytesIO(b), dtype=str, encoding="utf-8")
    ident = frames["ident_"]
    ident = ident[ident.Province == "ON"].copy()
    progs = frames["new_ongoing_programs_"]
    progs = progs[progs.BN.isin(ident.BN) & progs.Description.notna()]
    progs = progs.assign(_o=progs["Program Type"].map({"OP": 0, "NP": 1}).fillna(2)).sort_values(["BN", "_o"])
    ptext = progs.groupby("BN").Description.apply(lambda s: " ".join(x.strip() for x in s)[:2000])
    fpe = progs.groupby("BN").FPE.max()
    web = frames["weburl_"].rename(columns={"BN/NE": "BN", "Contact URL": "url"})
    web = web[web.BN.isin(ident.BN)].groupby("BN").url.apply(lambda s: " ".join(s.dropna().astype(str)))
    df = pd.DataFrame({
        "bn": ident.BN, "legal_name": ident["Legal Name"], "name": ident["Account Name"],
        "category": ident.Category.map(CRA_CATEGORIES).fillna(ident.Category), "designation": ident.Designation,
        "address": (ident["Address Line 1"].fillna("") + " " + ident["Address Line 2"].fillna("")).str.strip(),
        "city": ident.City, "postal_code": ident["Postal Code"]})
    df["programs"] = df.bn.map(ptext)
    df["fiscal_period_end"] = df.bn.map(fpe)
    df["websites"] = df.bn.map(web)
    return df.reset_index(drop=True), info_for(
        f"https://open.canada.ca/data/dataset/{pk['name']}", f"{year} List of charities (ident, programs, web addresses)",
        "Open Government Licence - Canada (Canada Revenue Agency)", "Yearly", "Canada Revenue Agency",
        f"{year} release; Ontario charities only")


# Agencies whose own location pages carry schema.org details (name, address, phone, email, hours).
# Only sites whose robots.txt allows it; one page every ~0.7 s. Not open data: credit and ask before reuse.
ORG_SITES = {
    "org_ymca": dict(org="YMCA of Greater Toronto", base="https://www.ymcagta.org",
                     sitemap="https://www.ymcagta.org/sitemap.xml", include=r"/find-a-y/[^/?#]+$",
                     licence="Public web pages (YMCA of Greater Toronto); credit and link; ask before reuse"),
}


def _jsonld_places(html_text):
    out = []
    for block in re.findall(r'<script[^>]*application/ld\+json[^>]*>(.*?)</script>', html_text, re.S | re.I):
        try:
            data = json.loads(block.strip())
        except ValueError:
            continue
        nodes = data.get("@graph", [data]) if isinstance(data, dict) else data
        for n in nodes if isinstance(nodes, list) else [nodes]:
            if isinstance(n, dict) and isinstance(n.get("address"), dict):
                out.append(n)
    return out


def _hours_text(spec):
    days = {"Monday": "Mon", "Tuesday": "Tue", "Wednesday": "Wed", "Thursday": "Thu", "Friday": "Fri", "Saturday": "Sat", "Sunday": "Sun"}
    parts = []
    for h in spec if isinstance(spec, list) else [spec]:
        if not isinstance(h, dict) or not h.get("opens"):
            continue
        for d in h.get("dayOfWeek") if isinstance(h.get("dayOfWeek"), list) else [h.get("dayOfWeek")]:
            d = str(d or "").rsplit("/", 1)[-1]
            if d in days:
                parts.append(f"{days[d]} {h['opens'][:5]}-{h['closes'][:5]}")
    return "; ".join(parts) or None


def load_org_site(source_id):
    import urllib.robotparser
    site = ORG_SITES[source_id]
    rp = urllib.robotparser.RobotFileParser(site["base"] + "/robots.txt")
    rp.read()
    ua = UA["User-Agent"]
    sm = http_bytes(site["sitemap"]).decode("utf-8", "replace")
    urls = re.findall(r"<loc>([^<]+)</loc>", sm)
    for sub in [u for u in urls if u.endswith(".xml")][:20]:
        urls += re.findall(r"<loc>([^<]+)</loc>", http_bytes(sub).decode("utf-8", "replace"))
    pages = sorted({u for u in urls if re.search(site["include"], u) and rp.can_fetch(ua, u)})
    rows, failed = [], 0
    for i, u in enumerate(pages, 1):
        time.sleep(0.7)
        try:
            h = http_bytes(u, 60).decode("utf-8", "replace")
        except Exception:
            failed += 1
            continue
        desc = re.search(r'<meta\s+name="description"\s+content="([^"]*)"', h, re.I)
        for n in _jsonld_places(h)[:1]:
            a = n["address"]
            rows.append(dict(url=u, name=html.unescape(n.get("name") or ""), type=n.get("@type"),
                             street=a.get("streetAddress"), city=a.get("addressLocality"), postal_code=a.get("postalCode"),
                             province=a.get("addressRegion"), phone=n.get("telephone"), email=n.get("email"),
                             hours=_hours_text(n.get("openingHoursSpecification")),
                             latitude=(n.get("geo") or {}).get("latitude"), longitude=(n.get("geo") or {}).get("longitude"),
                             description=html.unescape(desc.group(1)).strip() if desc else None))
        if i % 100 == 0:
            print(f"   {source_id}: {i}/{len(pages)} pages", flush=True)
    if not rows:
        raise SkipSource(f"no location details found on {len(pages)} pages")
    return pd.DataFrame(rows), info_for(site["base"], site["sitemap"], site["licence"], "Weekly crawl of location pages",
                                        site["org"], f"{len(pages)} location pages read, {failed} failed; robots.txt respected")


ADZUNA_MARKET = {  # one call each, cached for good: Toronto salary and vacancy figures
    "histogram": ("histogram", {"where": "Toronto, Ontario"}),
    "history": ("history", {"location0": "Canada", "location1": "Ontario", "location2": "Toronto", "months": 12}),
    "geodata": ("geodata", {"location0": "Canada", "location1": "Ontario"}),
    "top_companies": ("top_companies", {"where": "Toronto, Ontario"}),
}


def load_adzuna_market():
    aid, akey = env("ADZUNA_APP_ID"), env("ADZUNA_APP_KEY")
    if not (aid and akey):
        raise SkipSource("no key: set ADZUNA_APP_ID and ADZUNA_APP_KEY in .env")
    rows, calls = [], 0
    for name, (endpoint, params) in ADZUNA_MARKET.items():
        cache = RAW / "adzuna_market" / f"{name}.json"
        if cache.exists() and env("ADZUNA_REFRESH") != "1":
            data = json.loads(cache.read_text(encoding="utf-8"))
        else:
            q = urllib.parse.urlencode({"app_id": aid, "app_key": akey, "content-type": "application/json", **params})
            try:
                calls += 1
                raw = http_bytes(f"https://api.adzuna.com/v1/api/jobs/ca/{endpoint}?{q}")
            except Exception as e:  # never retry: every call counts against the 25-call testing plan
                print(f"   adzuna {endpoint}: failed ({type(e).__name__}); not retried", flush=True)
                continue
            save_raw("adzuna_market", f"{name}.json", raw)
            data = json.loads(raw)
            time.sleep(1.5)
        fetched = dt.datetime.fromtimestamp(cache.stat().st_mtime).isoformat(timespec="seconds") if cache.exists() else None
        if name == "histogram":
            for k, v in (data.get("histogram") or {}).items():
                rows.append(dict(measure="salary_histogram", key=int(float(k)), value=v, fetched=fetched))
        elif name == "history":
            for k, v in (data.get("month") or {}).items():
                rows.append(dict(measure="average_salary_by_month", key=k, value=v, fetched=fetched))
        elif name == "geodata":
            for loc in data.get("locations") or []:
                rows.append(dict(measure="vacancies_by_region", key=(loc.get("location") or {}).get("display_name"),
                                 value=loc.get("count"), fetched=fetched))
        elif name == "top_companies":
            for c in data.get("leaderboard") or []:
                rows.append(dict(measure="vacancies_by_company", key=c.get("canonical_name"), value=c.get("count"),
                                 average_salary=c.get("average_salary"), fetched=fetched))
    if not rows:
        raise SkipSource("no Adzuna market data returned")
    return pd.DataFrame(rows), info_for("https://developer.adzuna.com/", "api.adzuna.com/v1/api/jobs/ca/{histogram,history,geodata,top_companies}",
                                        "Adzuna API terms (attribution 'Jobs by Adzuna'; commercial use needs licence)",
                                        "Cached; refresh with ADZUNA_REFRESH=1", "Adzuna",
                                        f"Toronto salary distribution, 12-month average salary, vacancies by Ontario region and by company; {calls} API calls this run")


def load_jooble():
    key = env("JOOBLE_API_KEY")
    if not key:
        raise SkipSource("no key: set JOOBLE_API_KEY in .env (register at jooble.org/api/about)")
    # Quota is not published: cache every page and reuse it unless JOOBLE_REFRESH=1.
    cache = RAW / "jooble_toronto" / "results.json"
    if cache.exists() and env("JOOBLE_REFRESH") != "1":
        pages = json.loads(cache.read_text(encoding="utf-8"))
        note = f"cached {len(pages)} pages from {dt.datetime.fromtimestamp(cache.stat().st_mtime):%Y-%m-%d %H:%M} (no API calls)"
    else:
        pages, calls, total = [], 0, None
        for p in range(1, int(env("JOOBLE_MAX_PAGES") or 5) + 1):
            try:
                calls += 1
                d = json.loads(http_post(f"https://{env('JOOBLE_HOST') or 'ca.jooble.org'}/api/{key}",
                                         json.dumps({"keywords": "", "location": "Toronto, ON", "page": str(p)}).encode(),
                                         {"Content-Type": "application/json"}))
            except Exception as e:  # stop on the first error: never retry
                print(f"   jooble: stopped after {calls} calls ({type(e).__name__})", flush=True)
                break
            total = d.get("totalCount", total)
            if not d.get("jobs"):
                break
            pages.append(d["jobs"])
            time.sleep(1.5)
        if pages:
            save_raw("jooble_toronto", "results.json", json.dumps(pages).encode("utf-8"))
        note = f"{calls} API calls used this run; Jooble reports {total} Toronto jobs in total"
    rows = []
    for jobs in pages:
        for r in jobs:
            rows.append(dict(id=r.get("id"), title=strip_tags(r.get("title")), company=r.get("company"), location=r.get("location"),
                             salary=r.get("salary"), type=r.get("type"), source=r.get("source"), updated=r.get("updated"),
                             url=r.get("link"), snippet=strip_tags(r.get("snippet"))[:500]))
    return pd.DataFrame(rows), info_for("https://jooble.org/api/about", "jooble.org/api/{key}", "Jooble API (confirm reuse terms with Jooble)",
                                        "Cached; refresh with JOOBLE_REFRESH=1", "Jooble", f"Toronto, up to JOOBLE_MAX_PAGES; {note}")


def load_careerjet():
    affid, ip = env("CAREERJET_AFFID"), env("CAREERJET_USER_IP")
    if not (affid and ip):
        raise SkipSource("no key: set CAREERJET_AFFID and CAREERJET_USER_IP in .env (careerjet.com/partners)")
    endpoint = env("CAREERJET_ENDPOINT") or "https://public.api.careerjet.net/search"
    rows = []
    for p in range(1, int(env("CAREERJET_MAX_PAGES") or 10) + 1):
        q = urllib.parse.urlencode({"locale_code": "en_CA", "location": "Toronto", "affid": affid, "user_ip": ip,
                                    "user_agent": UA["User-Agent"], "pagesize": 99, "page": p})
        d = json.loads(http_bytes(f"{endpoint}?{q}"))
        jobs = d.get("jobs") or []
        if not jobs:
            break
        for r in jobs:
            rows.append(dict(title=strip_tags(r.get("title")), company=r.get("company"), location=r.get("locations"),
                             date=r.get("date"), salary=r.get("salary"), url=r.get("url"), snippet=strip_tags(r.get("description"))[:500]))
        if p >= int(d.get("pages") or 1):
            break
        time.sleep(1)
    return pd.DataFrame(rows), info_for("https://www.careerjet.com/partners/", endpoint, "Careerjet affiliate terms",
                                        "Live (on each run)", "Careerjet", "Toronto")


def load_eoworks():
    """Employment Ontario service providers published by WCG, the service system manager for Toronto,
    York, Peel and Ottawa (eoworks.ca). One page lists every provider and location; crawl-delay 10s respected."""
    url = "https://eoworks.ca/about-us/service-providers/"
    t = http_bytes(url).decode("utf-8", "replace")
    save_raw("emp_eoworks", "service-providers.html", t.encode("utf-8"))
    rows = []
    starts = [m.start() for m in re.finditer(r'<div data-provider="\d+" data-regions="', t)] + [len(t)]
    for a, b in zip(starts, starts[1:]):
        blk = t[a:b]
        pid = re.search(r'data-provider="(\d+)"', blk).group(1)
        name = strip_tags((re.search(r'<button[^>]*>(.*?)</button>', blk, re.S) or [None, ""])[1])
        body = re.search(r'class="accordion-body[^"]*">(.*?)(?:<h5|<div data-region=)', blk, re.S)
        desc = strip_tags(body.group(1))[:1500] if body else None
        locs = [m.start() for m in re.finditer(r'<div data-region="[^"]+" data-coords=', blk)] + [len(blk)]
        for la, lb in zip(locs, locs[1:]):
            lt = blk[la:lb]
            region = re.search(r'data-region="([^"]+)"', lt).group(1)
            coords = (re.search(r'data-coords="([^"]*)"', lt).group(1) or "").split("/")
            field = lambda label: strip_tags((re.search(rf"<b>{label}:</b>(.*?)(?:<div class=\"mt-|</div>\s*</div>|$)", lt, re.S) or [None, ""])[1]) or None
            addr = field("Address")
            types = [strip_tags(x) for x in re.findall(r'<span class="badge[^"]*"[^>]*>(.*?)</span>', lt, re.S)]
            if addr:
                addr = re.sub(r"\s*(General|Disability|French) Jobseeker Support.*$", "", addr).strip()
            rows.append(dict(provider_id=pid, name=name, region=region, address=addr,
                             postal_code=(POSTAL.search(addr or "") or [None])[0] if addr else None,
                             latitude=coords[0] if len(coords) == 2 else None, longitude=coords[1] if len(coords) == 2 else None,
                             service_types="; ".join(types) or None, email=field("Email"), phone=field("Phone"),
                             website=field("Website"), hours=field("Hours"), description=desc))
    return pd.DataFrame(rows), info_for(url, url, "Public web page (WCG Services / Employment Ontario); attribute",
                                        "Live (on each run)", "WCG Services (Employment Ontario service system manager)",
                                        "Current Employment Ontario providers in Toronto, York, Peel, Ottawa")




def load_city_mh_lines():
    """Crisis and emotional-support lines listed on the City of Toronto's mental health resources page."""
    url = "https://www.toronto.ca/community-people/health-wellness-care/health-programs-advice/mental-health-resources/"
    t = http_bytes(url).decode("utf-8", "replace")
    save_raw("mh_city_lines", "mental-health-resources.html", t.encode("utf-8"))
    rows = []
    for chunk in re.split(r"<p><strong>", t)[1:]:
        head = re.match(r'(?:<a href="([^"]+)"[^>]*>)?(.*?)(?:</a>)?</strong>', chunk, re.S)
        if not head:
            continue
        name = strip_tags(head.group(2))
        if not name or len(name) > 120 or re.search(r"\b211\b", name):  # 211 excluded by project decision
            continue
        body = chunk[:chunk.find("</ul>", chunk.find("<ul>")) + 5] if "<ul>" in chunk[:3000] else chunk[:1500]
        desc = strip_tags(" ".join(re.findall(r"<p>(.*?)</p>", body, re.S)))[:500] or strip_tags(body.split("<ul>")[0])[:500]
        items = [strip_tags(x) for x in re.findall(r"<li>(.*?)(?=<li>|</li>|<ul>)", body, re.S)]
        contact = [x for x in items if re.match(r"(?i)(call|text|tty|chat|email|phone)", x)]
        hours = [x for x in items if re.search(r"(?i)available|a\.m\.|p\.m\.|24/7|monday|weekday", x) and x not in contact]
        if not contact:
            continue
        rows.append(dict(name=name, url=head.group(1), description=desc, contact="; ".join(contact)[:300],
                         hours="; ".join(dict.fromkeys(hours))[:300] or None))
    return pd.DataFrame(rows).drop_duplicates(subset=["name"]), info_for(
        url, url, "City of Toronto website content (reuse with attribution)", "As updated by the City",
        "City of Toronto (Toronto Public Health)", "Crisis and emotional-support lines; 211 entry excluded")



def load_navigi():
    """Navigi (HelpSeeker) open directory: Ontario bulk export. Reuse allowed with attribution to navigi.ca and
    the listing page; bulk access via the published exports, per navigi.ca/developers."""
    url = "https://navigi.ca/on/export.ndjson.gz"
    b = http_bytes(url, 300)
    save_raw("navigi_on", "export.ndjson.gz", b)
    import gzip
    rows = []
    for line in gzip.decompress(b).decode("utf-8").splitlines():
        if not line.strip():
            continue
        r = json.loads(line)
        rows.append({k: ("; ".join(map(str, v)) if isinstance(v, list) else json.dumps(v) if isinstance(v, dict) else v)
                     for k, v in r.items()})
    df = pd.DataFrame(rows)
    return df, info_for("https://navigi.ca/about-the-data/", url,
                        "Open data: reuse with attribution to navigi.ca and a link to the listing (navigi.ca/terms)",
                        "Per export (HelpSeeker snapshot 2025-03-14; websites checked Mar 2026)", "Navigi / HelpSeeker Technologies",
                        "Ontario listings; each has verified date, stale flag and confidence level")



# --- thin categories and mentoring (Dec 2026) ----------------------------------------------

def load_cleo_specialty():
    """CLEO's directory of specialty community legal clinics (Ontario-wide; many are in Toronto)."""
    url = "https://www.cleo.on.ca/en/publications/ontario/specialty-community-legal-clinics"
    L = page_lines(http_bytes(url))
    starts = [k for k in range(len(L) - 1) if 3 < len(L[k]) < 90 and not L[k].endswith(".") and len(L[k + 1]) > 80
              and not POSTAL.search(L[k]) and not PHONE.search(L[k])]
    rows = []
    for a, b in zip(starts, starts[1:] + [len(L)]):
        blk = L[a:b]
        if len(blk) < 2:
            continue
        addr = next((x for x in blk if POSTAL.search(x)), None)
        rows.append(dict(name=blk[0], description=blk[1][:600], address=addr,
                         postal_code=POSTAL.search(addr).group(0) if addr else None,
                         phone="; ".join(x for x in blk if re.search(r"\d{3}-\d{3}-\d{4}", x))[:200] or None,
                         website=next((x for x in blk if re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}(/\S*)?", x)), None)))
    return pd.DataFrame([r for r in rows if r["address"] or r["phone"]]), info_for(
        url, url, "CLEO publication; attribute", "As published", "CLEO", "Specialty clinics (tenants, seniors, disability, Black, Indigenous, workers, etc.)")


def load_tassc():
    """TASSC member agencies (Indigenous-led and -serving organizations in Toronto), from TASSC's own site."""
    url = "https://tassc.ca/?page_id=38"
    t = http_bytes(url).decode("utf-8", "replace")
    save_raw("ind_tassc", "member-agencies.html", t.encode("utf-8"))
    L = page_lines(t.encode("utf-8"))
    rows = []
    for k, x in enumerate(L):
        if x == "Contact Info" and k > 0:
            name = L[k - 1]
            nxt = L[k + 1:k + 30]
            stop = next((i for i, y in enumerate(nxt) if y in ("Contact Info",)), len(nxt))
            blk = nxt[:stop]
            addr = " ".join(y for y in blk[:6] if POSTAL.search(y) or re.match(r"\d+\s+\w", y)) or None
            phone = next((re.sub(r"^T:\s*", "", y) for y in blk if PHONE.search(y)), None)
            i = blk.index("At a Glance") if "At a Glance" in blk else -1
            desc = " ".join(blk[i + 1:i + 3])[:500] if i >= 0 else None
            rows.append(dict(name=name, address=addr, phone=phone, description=desc))
    df = pd.DataFrame(rows).drop_duplicates(subset=["name"])
    sites = [u for u in dict.fromkeys(re.findall(r'href="(https?://[^"]+)"', t))
             if "tassc" not in u and not re.search(r"donat|contact|canadahelps|google|wordpress|gravatar|font", u)]
    df["website"] = None
    for i, r in df.iterrows():  # match each agency to the homepage link whose domain shares a word with its name
        words = {w for w in re.findall(r"[a-z]{4,}", r["name"].lower())}
        hit = next((u for u in sites if any(w in u.lower() for w in words)), None)
        df.at[i, "website"] = hit
    return df, info_for(url, url, "Public web page (TASSC); attribute", "Live (on each run)", "TASSC",
                        "Member agencies of the Toronto Aboriginal Support Services Council")


def load_triec_partners():
    """TRIEC Mentoring Partnership community and referral partners (newcomer professional mentoring)."""
    url = "https://www.mentoringpartnership.ca/about-us/community-partners/"
    t = http_bytes(url).decode("utf-8", "replace")
    save_raw("opp_triec", "community-partners.html", t.encode("utf-8"))
    rows = []
    for href, inner in re.findall(r'<a[^>]+href="(https?://[^"]+)"[^>]*>(.*?)</a>', t, re.S):
        if "mentoringpartnership" in href or re.search(r"facebook|twitter|linkedin|instagram|youtube|google", href):
            continue
        if "<img" not in inner or "wp-content/uploads" not in inner:  # partner logos only
            continue
        alt = re.search(r'alt="([^"]+)"', inner)
        name = strip_tags(alt.group(1)) if alt else ""
        name = name or urllib.parse.urlparse(href).netloc.replace("www.", "")
        if name and len(name) < 120:
            rows.append(dict(name=re.sub(r"(?i)\s*logo$", "", name), website=href))
    df = pd.DataFrame(rows).drop_duplicates(subset=["website"])
    df["program"] = "TRIEC Mentoring Partnership partner (mentoring for newcomer professionals)"
    return df, info_for(url, url, "Public web page (TRIEC Mentoring Partnership); attribute", "Live (on each run)",
                        "TRIEC Mentoring Partnership", "Partners who register newcomers for professional mentoring")


def load_cra_tax_clinics():
    """CRA free tax clinic directory (Toronto). Seasonal: most clinics are listed for March-April."""
    base = "https://apps.cra-arc.gc.ca/ebci/oecv/external/prot/"
    import http.cookiejar
    jar = http.cookiejar.CookieJar()
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    op.addheaders = list(UA.items())
    form = op.open(base + "startClinicSearch.action?request_locale=en_CA", timeout=60).read().decode("utf-8", "replace")
    tok = re.search(r'name="token" value="([^"]+)"', form)
    body = urllib.parse.urlencode({"struts.token.name": "token", "token": tok.group(1) if tok else "", "searchCriteriaProvCd": "ON",
                                   "searchCriteriaCity": "Toronto", "wizVO.language": "EN", "action:startClinicSearch": "Search"}).encode()
    res = op.open(urllib.request.Request(base + "cli_srch_01_srch.action", data=body), timeout=60).read().decode("utf-8", "replace")
    save_raw("inc_cra_tax_clinics", "search-toronto.html", res.encode("utf-8"))
    if "No clinics are available" in res:
        raise SkipSource("off-season: CRA lists no Ontario clinics right now (most run March-April)")
    rows = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", res, re.S):
        cells = [strip_tags(c) for c in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)]
        if len(cells) >= 3:
            rows.append(dict(name=cells[0], address=cells[1], detail="; ".join(cells[2:])[:500]))
    return pd.DataFrame(rows), info_for("https://www.canada.ca/en/revenue-agency/services/tax/individuals/community-volunteer-income-tax-program/need-a-hand-complete-your-tax-return.html",
                                        base, "Government of Canada website content (reuse with attribution)", "Seasonal", "Canada Revenue Agency (CVITP)",
                                        "Free tax clinics in Toronto for modest incomes")


# --- more jobs, programs and places (Dec 2026 sweep) ------------------------------

SCRAPED_JOB_SOURCES = {"linkedin", "indeed", "glassdoor", "ziprecruiter"}  # their terms forbid scraping


def _freehire_extra(j):
    """pay, perks, experience and education from freehire's enrichment of the posting"""
    e = j.get("enrichment") or {}
    got = _pay(e.get("salary_min"), e.get("salary_max"), e.get("salary_period"), e.get("salary_currency"))
    perks = [str(p).replace("_", " ") for p in (j.get("perks") or []) if p]
    yrs = e.get("experience_years_min")
    return dict(pay_min=got.get("pay_min"), pay_max=got.get("pay_max"), pay_period=got.get("pay_period"),
                perks=", ".join(perks) or None, experience_years=yrs if isinstance(yrs, (int, float)) else None,
                education_level=_words(e.get("education_level")), seniority=_words(e.get("seniority")))


def load_freehire_postings():
    """Toronto postings from freehire's keyless API (personal / non-commercial research use only;
    product use needs a freehire API plan). Rows that freehire took from sites whose terms forbid
    scraping are left out. Paged per category to stay under the API's offset limit."""
    base = "https://freehire.me/api/v1/jobs"
    facets = json.loads(http_bytes(f"{base}/facets?cities=Toronto"))["data"]["facets"]
    cats = sorted((facets.get("category") or {}).items(), key=lambda kv: -kv[1])
    rows, calls, dropped = {}, 0, 0
    for cat, n in cats:
        off = 0
        while off < min(n, 9900) + 100:
            time.sleep(0.3)  # guest tier allows 300 requests / 60 s
            calls += 1
            try:
                d = json.loads(http_bytes(f"{base}/search?cities=Toronto&category={cat}&limit=100&offset={off}", 60))
            except Exception:
                break
            data = d.get("data") or []
            for j in data:
                if str(j.get("source")).lower() in SCRAPED_JOB_SOURCES:
                    dropped += 1
                    continue
                rows[j.get("public_slug")] = dict(
                    slug=j.get("public_slug"), source=j.get("source"), title=j.get("title"), company=j.get("company"),
                    location=j.get("location"), category=j.get("category"), experience_level=j.get("experience_level"),
                    employment_type=j.get("employment_type"), work_mode=j.get("work_mode"), is_tech=j.get("is_tech"),
                    posted_at=j.get("posted_at"), apply_url=j.get("apply_url"), research_only=1,
                    **_freehire_extra(j))
            if len(data) < 100:
                break
            off += 100
    return pd.DataFrame(list(rows.values())), info_for(
        "https://freehire.me/docs/api", f"{base}/search?cities=Toronto (per category)",
        "freehire data licence: keyless use is personal / non-commercial; shown on the free, non-commercial portal by the owner's decision (2026-12-06)",
        "Live (on each run)", "freehire.me", f"{calls} requests; {dropped} rows from LinkedIn/Indeed/Glassdoor/ZipRecruiter left out")


def load_tor_events():
    meta = toronto_pkg("festivals-events")
    url = next(x["url"] for x in meta["resources"] if (x.get("format") or "").upper() == "JSON")
    b = http_bytes(url)
    save_raw("tor_events", "events.json", b)
    ev = json.loads(b)
    ev = ev.get("value", ev) if isinstance(ev, dict) else ev
    rows = []
    for e in ev:
        dates = e.get("event_dates") or []
        locs = [l for d in dates for l in (d.get("locations") or [])]
        rows.append(dict(id=e.get("id") or e.get("calendar_id"), name=e.get("event_name") or e.get("name"),
                         category="; ".join(e.get("event_category") or []) if isinstance(e.get("event_category"), list) else e.get("event_category"),
                         start=e.get("event_startdate") or e.get("calendar_date"), end=e.get("event_enddate"),
                         location=locs[0] if locs else e.get("location"), free=e.get("free_event"), cost=e.get("cost_notes"),
                         accessible=e.get("accessible_event"), url=e.get("event_website") or e.get("url"),
                         description=strip_tags(e.get("event_description") or e.get("description"))[:600]))
    return pd.DataFrame(rows), info_for("https://open.toronto.ca/dataset/festivals-events/", url,
                                        meta.get("license_title") or "Open Government Licence - Toronto", "Real-time", "City of Toronto",
                                        "City events calendar")


def load_tor_address_points():
    """City of Toronto address points (open data) used to add coordinates to services by street address."""
    df, info = load_toronto("tor_address_points", "address-points-municipal-toronto-one-address-repository", ["Address Points"])
    keep = [c for c in df.columns if c.upper() in ("ADDRESS_NUMBER", "ADDRESS_FULL", "LINEAR_NAME_FULL", "LINEAR_NAME", "MUNICIPALITY_NAME", "POSTAL_CODE", "GEOMETRY", "LO_NUM", "LINEAR_NAME_FULL_LEGAL")]
    return df[keep] if keep else df, info


def load_osm_hours():
    """Named places in Toronto with opening hours in OpenStreetMap (community-mapped, ODbL), from one Overpass query.
    Shops, restaurants and similar are left out; normalize.py matches the rest to listings by place and name."""
    q = ('[out:json][timeout:180];(nwr["opening_hours"]["name"][!"shop"]'
         '["amenity"!~"^(restaurant|cafe|fast_food|bar|pub|ice_cream|fuel|bank|atm|parking|car_wash|pharmacy|nightclub)$"]'
         '(43.58,-79.64,43.86,-79.11);nwr["opening_hours"]["name"]["shop"~"^(charity|second_hand)$"](43.58,-79.64,43.86,-79.11););'
         'out center tags;')
    b, last = None, None
    for server in ("https://overpass-api.de/api/interpreter", "https://overpass.kumi.systems/api/interpreter",
                   "https://maps.mail.ru/osm/tools/overpass/api/interpreter"):
        try:
            req = urllib.request.Request(server, data=urllib.parse.urlencode({"data": q}).encode(),
                                         headers={"User-Agent": "city-resources-research/0.2 (Toronto help directory; one query per refresh)"})
            with urllib.request.urlopen(req, timeout=240) as r:
                b = r.read()
            if not b.lstrip().startswith(b"{"):  # an error page sent as a normal answer
                raise ValueError(f"{server} answered with an error page")
            break
        except Exception as e:  # a busy public server: try the next one
            b = None
            last = e
            time.sleep(5)
    if b is None:
        raise last
    save_raw("osm_hours", "overpass.json", b)
    skip_amenity = {"restaurant", "cafe", "bar", "pub", "fast_food", "ice_cream", "nightclub", "fuel", "car_wash",
                    "car_rental", "bank", "atm", "parking", "bicycle_rental", "cinema", "theatre", "casino", "vending_machine",
                    "post_box", "charging_station", "marketplace", "pharmacy", "veterinary", "bureau_de_change", "money_transfer"}
    rows = []
    for e in json.loads(b).get("elements", []):
        t = e.get("tags") or {}
        if t.get("shop") and t.get("shop") not in ("charity", "second_hand"):
            continue
        if t.get("amenity") in skip_amenity or t.get("tourism") or t.get("craft") or t.get("leisure") in ("fitness_centre", "sports_centre") and not t.get("operator"):
            continue
        lat = e.get("lat") or (e.get("center") or {}).get("lat")
        lon = e.get("lon") or (e.get("center") or {}).get("lon")
        if lat is None:
            continue
        rows.append(dict(osm_id=f"{e['type']}/{e['id']}", name=t.get("name"), latitude=lat, longitude=lon,
                         opening_hours=t.get("opening_hours"), kind=t.get("amenity") or t.get("office") or t.get("healthcare")
                         or t.get("social_facility") or t.get("leisure") or t.get("shop") or "",
                         website=t.get("website") or t.get("contact:website"), phone=t.get("phone") or t.get("contact:phone"),
                         street=" ".join(x for x in (t.get("addr:housenumber"), t.get("addr:street")) if x) or None))
    return pd.DataFrame(rows), info_for("https://www.openstreetmap.org/copyright", "Overpass API: named places with opening_hours, Toronto",
                                        "Open Database Licence (ODbL) - (c) OpenStreetMap contributors", "Live (on each run)",
                                        "OpenStreetMap contributors", "used only to add opening hours to listings")


def load_tor_dinesafe():
    """DineSafe: every food premises Toronto Public Health inspects (restaurants, take-outs, cafés, groceries, food
    courts, institutions), one row per inspection finding; normalize.py keeps the latest inspection per place."""
    df, info = load_toronto("tor_dinesafe", "dinesafe")
    keep = [c for c in ("estId", "estName", "address", "phone", "inspectionStatus", "inspectionDate", "severity",
                        "OutcomeDesc", "deficiencyDesc", "latitude", "longitude") if c in df.columns]
    return df[keep], info


def load_tor_food_licences():
    """The City's business licences for eating or drinking establishments and take-out or retail food (active ones):
    says what kind of place a DineSafe premises is."""
    df, info = load_toronto("tor_food_licences", "municipal-licensing-and-standards-business-licences-and-permits",
                            ["Business licences data"])
    df = df[df["Category"].isin(["EATING OR DRINKING ESTABLISHMENT", "TAKE-OUT OR RETAIL FOOD ESTABLISHMENT"])]
    df = df[df["Cancel Date"].fillna("").astype(str).str.strip() == ""]
    keep = ["Category", "Licence No.", "Operating Name", "Business Phone", "Licence Address Line 1",
            "Licence Address Line 2", "Ward", "Issued", "Endorsements"]
    return df[[c for c in keep if c in df.columns]], info


def load_osm_food():
    """Restaurants, cafés, take-outs, bars, pubs, ice cream and food courts mapped in OpenStreetMap in Toronto
    (community-mapped, ODbL): kind, cuisine and opening hours, matched to DineSafe premises by place and name."""
    # Toronto in four tiles: one query for the whole city is too heavy for the public servers
    tiles = [(43.58, -79.64, 43.72, -79.375), (43.58, -79.375, 43.72, -79.11),
             (43.72, -79.64, 43.86, -79.375), (43.72, -79.375, 43.86, -79.11)]
    elements, raw = {}, []
    for (s, w, n, e_) in tiles:
        q = (f'[out:json][timeout:200];nwr["amenity"~"^(restaurant|cafe|fast_food|bar|pub|ice_cream|food_court|biergarten)$"]'
             f'["name"]({s},{w},{n},{e_});out center tags;')
        b, last = None, None
        for server in ("https://overpass-api.de/api/interpreter", "https://overpass.kumi.systems/api/interpreter",
                       "https://maps.mail.ru/osm/tools/overpass/api/interpreter"):
            try:
                req = urllib.request.Request(server, data=urllib.parse.urlencode({"data": q}).encode(),
                                             headers={"User-Agent": "city-resources-research/0.2 (Toronto help directory; one query per refresh)"})
                with urllib.request.urlopen(req, timeout=260) as r:
                    b = r.read()
                if not b.lstrip().startswith(b"{"):
                    raise ValueError(f"{server} answered with an error page")
                break
            except Exception as ex:  # a busy public server: try the next one
                b, last = None, ex
                time.sleep(10)
        if b is None:
            raise last
        raw.append(b)
        for el in json.loads(b).get("elements", []):
            elements[f"{el['type']}/{el['id']}"] = el
        time.sleep(5)  # be polite between tiles
    save_raw("osm_food", "overpass.json", b"[" + b",".join(raw) + b"]")
    rows = []
    for e in elements.values():
        t = e.get("tags") or {}
        lat = e.get("lat") or (e.get("center") or {}).get("lat")
        lon = e.get("lon") or (e.get("center") or {}).get("lon")
        if lat is None:
            continue
        rows.append(dict(osm_id=f"{e['type']}/{e['id']}", name=t.get("name"), latitude=lat, longitude=lon,
                         kind=t.get("amenity"), cuisine=t.get("cuisine"), opening_hours=t.get("opening_hours"),
                         website=t.get("website") or t.get("contact:website"), phone=t.get("phone") or t.get("contact:phone"),
                         street=" ".join(x for x in (t.get("addr:housenumber"), t.get("addr:street")) if x) or None,
                         wheelchair=t.get("wheelchair"), takeaway=t.get("takeaway"), delivery=t.get("delivery"),
                         diet_halal=t.get("diet:halal"), diet_vegetarian=t.get("diet:vegetarian"), diet_vegan=t.get("diet:vegan")))
    return pd.DataFrame(rows), info_for("https://www.openstreetmap.org/copyright", "Overpass API: food and drink places, Toronto",
                                        "Open Database Licence (ODbL) - (c) OpenStreetMap contributors", "Live (on each run)",
                                        "OpenStreetMap contributors", "kind, cuisine and opening hours for the food places map")


def load_tor_neighbourhoods():
    """City of Toronto's 158 social planning neighbourhoods (boundaries), to say which neighbourhood a place is in."""
    df, info = load_toronto("tor_neighbourhoods", "neighbourhoods", ["Neighbourhoods"])
    keep = [c for c in df.columns if c.upper() in ("AREA_LONG_CODE", "AREA_NAME", "AREA_SHORT_CODE", "GEOMETRY")]
    return df[keep] if keep else df, info


def load_tor_wards():
    """City of Toronto's 25 wards (boundaries)."""
    df, info = load_toronto("tor_wards", "city-wards", ["City Wards Data"])
    keep = [c for c in df.columns if c.upper() in ("AREA_SHORT_CODE", "AREA_NAME", "AREA_DESC", "GEOMETRY")]
    return df[keep] if keep else df, info


def load_ttc_stops():
    """TTC stops and stations from the TTC's open GTFS schedule data, with the kinds of route that stop there
    (subway, streetcar, bus), so a place can say its nearest station and stop."""
    meta = http_json(f"{TOR}/api/3/action/package_show?id=ttc-routes-and-schedules")["result"]
    res = next(r for r in meta["resources"] if (r.get("format") or "").upper() == "ZIP")
    b = http_bytes(res["url"])
    save_raw("ttc_stops", "gtfs.zip", b)
    z = zipfile.ZipFile(io.BytesIO(b))
    rd = lambda n: pd.read_csv(z.open(n), dtype=str)
    stops, routes, trips = rd("stops.txt"), rd("routes.txt"), rd("trips.txt")[["trip_id", "route_id"]]
    kind = dict(zip(routes.route_id, routes.route_type.map({"0": "streetcar", "1": "subway", "3": "bus"})))
    rname = dict(zip(routes.route_id, routes.route_short_name.fillna("") ))
    trip_route = dict(zip(trips.trip_id, trips.route_id))
    seen = {}
    for chunk in pd.read_csv(z.open("stop_times.txt"), dtype=str, usecols=["trip_id", "stop_id"], chunksize=500_000):
        chunk = chunk.drop_duplicates()
        for t, s in zip(chunk.trip_id, chunk.stop_id):
            seen.setdefault(s, set()).add(trip_route.get(t))
    stops["kinds"] = stops.stop_id.map(lambda s: ",".join(sorted({kind.get(r) for r in seen.get(s, ()) if kind.get(r)})))
    stops["routes"] = stops.stop_id.map(lambda s: " ".join(sorted({rname.get(r) for r in seen.get(s, ()) if rname.get(r)},
                                                               key=lambda x: (len(x), x))[:8]))
    out = stops[["stop_id", "stop_name", "stop_lat", "stop_lon", "kinds", "routes"]]
    return out[out.kinds != ""].reset_index(drop=True), info_for(
        f"{TOR}/dataset/ttc-routes-and-schedules", res["url"], meta.get("license_title") or "Open Government Licence - Toronto",
        "As published (each schedule change)", "Toronto Transit Commission", "stops with the route kinds that serve them")


# --- mental health & addictions, disability, Indigenous -------------------------

TORONTO_BBOX = (43.58, 43.86, -79.64, -79.11)  # lat min/max, lng min/max


def in_toronto_bbox(lat, lng) -> bool:
    try:
        return TORONTO_BBOX[0] <= float(lat) <= TORONTO_BBOX[1] and TORONTO_BBOX[2] <= float(lng) <= TORONTO_BBOX[3]
    except (TypeError, ValueError):
        return False


def _hours_lines(lines: list[str]) -> str | None:
    day = re.compile(r"(?i)\b(mon|tue|wed|thu|fri|sat|sun)[a-z]*\b.*\d")
    h = [x for x in lines if day.search(x) and len(x) < 160]
    return "; ".join(dict.fromkeys(h))[:600] or None


def load_raam():
    url = "https://www.metaphi.ca/raam-clinics/"
    b = http_bytes(url)
    save_raw("mh_raam", "raam-clinics.html", b)
    m = re.search(r'x-data="raamClinics\((.*?)\)\s*"', b.decode("utf-8", "replace"), re.S)
    if not m:
        raise ValueError("RAAM clinic data not found on page")
    rows = []
    for c in json.loads(html.unescape(m.group(1))):
        ll = c.get("latlong") or {}
        tor = "toronto" in str(c.get("address")).lower() or in_toronto_bbox(ll.get("lat"), ll.get("lng"))
        r = dict(id=c.get("ID"), name=strip_tags(c.get("title")), address=c.get("address"), phone=c.get("phone"),
                 latitude=ll.get("lat"), longitude=ll.get("lng"), page=c.get("link"), website=c.get("website"),
                 is_toronto=int(tor), hours=None)
        if tor and c.get("link"):  # clinic pages carry hours; Toronto only
            time.sleep(1)
            try:
                r["hours"] = _hours_lines(page_lines(http_bytes(c["link"])))
            except Exception:
                pass
        rows.append(r)
    return pd.DataFrame(rows), info_for(url, url, "Public directory (META:PHI, Ontario Health funded); attribute",
                                        "Live (on each run)", "META:PHI provincial RAAM network",
                                        "Rapid Access Addiction Medicine clinics, Ontario; hours for Toronto clinics")


def load_ywho():
    base = "https://youthhubs.ca"
    idx = http_bytes(f"{base}/ywho-sites").decode("utf-8", "replace")
    links = list(dict.fromkeys(re.findall(r'href="(/site/[a-z0-9-]+)"', idx)))
    rows = []
    for path in links:
        slug = path.rsplit("/", 1)[-1]
        if not re.search(r"toronto|scarborough|thorncliffe", slug):
            continue
        time.sleep(1)
        b = http_bytes(base + path)
        save_raw("mh_ywho", f"{slug}.html", b)
        L = page_lines(b)
        title = next((x for x in L if "Youth Wellness Hub" in x), slug.replace("-", " ").title())
        addr = next((x for x in L if POSTAL.search(x) and len(x) < 160), None)
        phone = next((PHONE.search(x).group(0) for x in L if PHONE.search(x)), None)
        rows.append(dict(name=title, address=addr, phone=phone, hours=_hours_lines(L), url=base + path,
                         eligibility="Youth 12-25; walk-in mental health, substance use and wellness services"))
    return pd.DataFrame(rows), info_for(f"{base}/ywho-sites", "Hub pages", "Public web pages (Youth Wellness Hubs Ontario)",
                                        "Live (on each run)", "Youth Wellness Hubs Ontario", "Toronto hubs")


def load_scs():
    url = "https://www.canada.ca/en/health-canada/services/substance-use/supervised-consumption-sites/status-application.html"
    for attempt in range(3):
        try:
            t = http_bytes(url, 120).decode("utf-8", "replace")
            break
        except Exception:
            if attempt == 2:
                raise
            time.sleep(5)
    save_raw("mh_scs", "status-application.html", t.encode("utf-8"))
    rows = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", t, re.S):
        cells = [strip_tags(c) for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", tr, re.S)]
        if len(cells) >= 5 and cells[0] in ("Ontario",) and cells[1]:
            rows.append(dict(province=cells[0], city=cells[1], site=cells[2], address=cells[3],
                             detail="; ".join(cells[4:])[:400]))
    return pd.DataFrame(rows), info_for(url, url, "Government of Canada website content (reuse with attribution)",
                                        "As updated by Health Canada", "Health Canada", "Ontario sites with a current s.56.1 exemption")


def load_odsp_es():
    return load_ontario("dis_odsp_es", "ontario-disability-support-program-odsp-employment-supports-management-system",
                        lambda r: "provider-list-en" in r.get("url", ""))


def load_sa_offices():
    """Ontario social assistance office finder: ODSP, Ontario Works and ACSD offices for each Toronto FSA."""
    letters = "ABCEGHJKLMNPRSTVWXYZ"
    fsas = [f"M{d}{l}" for d in range(1, 10) for l in letters]
    seen, rows = {}, []
    for fsa in fsas:
        time.sleep(0.7)
        try:
            t = http_bytes(f"http://www.officelocator.mcss.gov.on.ca/connector.aspx?q={fsa}", 60).decode("utf-8", "replace")
        except Exception:
            continue
        for tr in re.findall(r"<tr id=\"trResultRow\d+\"[^>]*>(.*?)(?=<tr id=|</tbody>)", t, re.S):
            tds = re.findall(r"<td>(.*?)</td>", tr, re.S)
            if len(tds) < 2:
                continue
            prog = strip_tags(tds[0])
            body = tds[1]
            addr = strip_tags(re.split(r"<br\s*/?>", body)[0])
            key = (prog, addr)
            if key in seen:
                seen[key]["fsas"] += "," + fsa
                continue
            ptype = (re.search(r"\((OW|ODSP|ACSD)\)", prog) or re.search(r"<abbr[^>]*>(\w+)</abbr>", tds[0]))
            rec = dict(name=prog, program=ptype.group(1) if ptype else None, address=addr,
                       phone=(re.search(r"Phone</strong>:\s*([^<|&]+)", body) or [None, None])[1],
                       hours=strip_tags((re.search(r"Hours of Service</strong>:(.*?)(?:<input|<br|$)", body, re.S) or [None, ""])[1]) or None,
                       email=(re.search(r"mailto:([^\"]+)", body) or [None, None])[1], fsas=fsa)
            if rec["phone"]:
                rec["phone"] = re.sub(r"\s+", " ", rec["phone"]).strip()
            seen[key] = rec
            rows.append(rec)
    return pd.DataFrame(rows), info_for("https://www.ontario.ca/page/social-assistance-office-locations",
                                        "officelocator.mcss.gov.on.ca/connector.aspx?q=<FSA>",
                                        "Government of Ontario website content (reuse with attribution)", "Live (on each run)",
                                        "Ontario Ministry of Children, Community and Social Services",
                                        "ODSP, Ontario Works and ACSD offices serving Toronto FSAs (fsas = areas served)")


def load_tor_indigenous_orgs():
    meta = toronto_pkg("wellbeing-toronto-aboriginal-service-organizations")
    r = next(x for x in meta["resources"] if (x.get("format") or "").upper() == "XLSX")
    b = http_bytes(r["url"])
    save_raw("ind_tor_orgs", "aboriginal-service-organizations.xlsx", b)
    df = pd.read_excel(io.BytesIO(b), dtype=str)
    return df, {**info_for("https://open.toronto.ca/dataset/wellbeing-toronto-aboriginal-service-organizations/", r["url"],
                           meta.get("license_title") or "Open Government Licence - Toronto", meta.get("refresh_rate") or "",
                           "City of Toronto", "Retired Wellbeing Toronto layer; verify each organization"),
                "publisher_last_updated": (meta.get("last_refreshed") or "2020-03-04")[:10], "retired": bool(meta.get("is_retired"))}


SOURCES = [
    # id, name, category, needs, loader, notes
    ("tor_211_legacy", "211 Toronto extracts (Wellbeing Toronto - Youth, 23 topics)",
     "directory", "many", load_toronto_211,
     "Only openly licensed copy of 211 records found. Retired; records dated 2012-2016."),
    ("tor_shelter_occupancy", "Daily shelter & overnight service occupancy & capacity",
     "availability", "housing_shelter",
     lambda: load_toronto("tor_shelter_occupancy", "daily-shelter-overnight-service-occupancy-capacity",
                          ["Daily shelter overnight occupancy", "daily-shelter-overnight-service-occupancy-capacity-2025"]),
     "4 a.m. daily snapshot from the City's Shelter Management Information System."),
    ("tor_central_intake_calls", "Central Intake (shelter referral line) calls",
     "demand", "housing_shelter",
     lambda: load_toronto("tor_central_intake_calls", "central-intake-calls"),
     "Demand signal: calls and outcomes at the City's shelter intake line."),
    ("tor_shelter_flow", "Toronto shelter system flow",
     "demand", "housing_shelter",
     lambda: load_toronto("tor_shelter_flow", "toronto-shelter-system-flow"),
     "Monthly counts of people actively experiencing homelessness."),
    ("tor_community_centres", "Association of Community Centres (AOCCs)",
     "directory", "community_hub",
     lambda: load_toronto("tor_community_centres", "association-of-community-centres"), ""),
    ("tor_libraries", "Toronto Public Library branches",
     "directory", "community_hub",
     lambda: load_toronto("tor_libraries", "library-branch-general-information"),
     "Libraries host newcomer, job-search and settlement (LSP) services."),
    ("tor_library_events", "Toronto Public Library programs & events feed",
     "opportunity", "education_training",
     lambda: load_toronto("tor_library_events", "library-branch-programs-and-events-feed"),
     "Includes career, newcomer and digital-skills programs."),
    ("tor_child_care", "Licensed child care centres (Toronto)",
     "directory", "child_family",
     lambda: load_toronto("tor_child_care", "licensed-child-care-centres"), ""),
    ("tor_youth_employment", "City youth employment programs",
     "opportunity", "employment",
     lambda: load_toronto("tor_youth_employment", "youth-employment-programs"),
     "Aggregate youth hires by City division, not job listings."),
    ("on_settlement_agencies", "Ontario settlement agencies (Newcomer Settlement Program)",
     "directory", "settlement_newcomer",
     lambda: load_ontario("on_settlement_agencies", "newcomer-settlement-program",
                          lambda r: "settlement_agencies_en" in r.get("url", "")), ""),
    ("on_earlyon", "EarlyON Child and Family Centre locations",
     "directory", "child_family",
     lambda: load_ontario("on_earlyon", "earlyon-child-and-family-centre-locations",
                          lambda r: is_xlsx(r) and "_en_" in r.get("url", "")), ""),
    ("on_es_providers_2019", "Third-party Employment Service providers (pre-IES)",
     "directory", "employment",
     lambda: load_ontario("on_es_providers_2019", "third-party-employment-service-providers", is_xlsx),
     "Last published 2019, before Integrated Employment Services; many sites have changed."),
    ("on_college_programs", "Ontario public college programs (field of study)",
     "opportunity", "education_training",
     lambda: load_ontario("on_college_programs", "ontario-public-college-programs-postsecondary-field-of-study-table", is_xlsx),
     ""),
    ("fed_jobbank", "Job Bank job postings (latest month, Ontario)",
     "opportunity", "employment", load_jobbank, ""),
    ("ats_boards", "Company job boards via public ATS APIs (Canadian roles)",
     "opportunity", "employment", load_ats_boards,
     "Top boards on Greenhouse, Lever, Ashby, Recruitee; skews to large tech employers."),
    ("freehire_toronto", "freehire.me Toronto job counts (aggregate)",
     "opportunity", "employment", load_freehire_counts,
     "Aggregator of 8.2M postings from 486 sources incl. ATS boards and LinkedIn."),
    ("city_jobs", "City of Toronto job postings",
     "opportunity", "employment", load_city_jobs, ""),
    ("on_child_care", "Licensed child care centres and home child care agencies (Ontario)", "directory", "child_family", load_on_child_care, "Monthly"),
    ("org_ymca", "YMCA of Greater Toronto locations (ymcagta.org)", "directory", "child_family", lambda: load_org_site("org_ymca"), "Location pages; ask before reuse"),
    ("cra_charities", "Registered charities in Ontario (CRA List of charities)", "reference", "community_hub", load_cra_charities,
     "Describes agencies: category, programs in their own words, website"),
    ("adzuna_toronto", "Adzuna job postings (Toronto)", "opportunity", "employment", load_adzuna, "Needs ADZUNA_APP_ID/ADZUNA_APP_KEY"),
    ("adzuna_market", "Adzuna salary and vacancy figures (Toronto)", "labour market", "employment", load_adzuna_market, "Needs ADZUNA_APP_ID/ADZUNA_APP_KEY; 4 calls, cached"),
    ("jooble_toronto", "Jooble job postings (Toronto)", "opportunity", "employment", load_jooble, "Needs JOOBLE_API_KEY"),
    ("careerjet_toronto", "Careerjet job postings (Toronto)", "opportunity", "employment", load_careerjet, "Needs CAREERJET_AFFID/CAREERJET_USER_IP"),
    # programs
    ("tor_rec_registered", "City recreation: registered programs", "opportunity", "community_hub",
     lambda: load_toronto("tor_rec_registered", "registered-programs-and-drop-in-courses-offering", ["Registered Programs"]),
     "Parks, Forestry & Recreation courses (weekly refresh)"),
    ("tor_rec_dropin", "City recreation: drop-in programs", "opportunity", "community_hub",
     lambda: load_toronto("tor_rec_dropin", "registered-programs-and-drop-in-courses-offering", ["Drop-in"]), ""),
    ("tor_rec_locations", "City recreation: locations", "directory", "community_hub",
     lambda: load_toronto("tor_rec_locations", "registered-programs-and-drop-in-courses-offering", ["Locations"]), ""),
    ("tor_rec_facilities", "City recreation: facilities at each location", "reference", "community_hub",
     lambda: load_toronto("tor_rec_facilities", "registered-programs-and-drop-in-courses-offering", ["Facilities"]),
     "Pools, gyms, arenas and rooms at each recreation location (used to describe the location)"),
    # food, legal, government, health, education
    ("food_dailybread", "Daily Bread food banks (Find a Food Bank map)", "directory", "food", load_dailybread, ""),
    ("food_feedontario", "Feed Ontario member food banks", "directory", "food", load_feedontario, ""),
    ("food_nyh_agencies", "North York Harvest member agencies", "directory", "food", load_nyh_agencies, ""),
    ("legal_cleo_toronto", "Community legal clinics, Toronto (CLEO directory)", "directory", "legal", load_cleo_legal, ""),
    ("gov_serviceontario", "ServiceOntario locations", "directory", "government_services", load_serviceontario, ""),
    ("gov_service_canada", "Service Canada Centres near Toronto", "directory", "government_services", load_service_canada, ""),
    ("health_odhf", "Healthcare facilities (StatCan ODHF, Ontario)", "directory", "health", load_odhf,
     "Version 1.1 (2020); hospitals, ambulatory and residential care"),
    ("edu_odef", "Educational facilities (StatCan ODEF, Ontario)", "directory", "education_training", load_odef, ""),
    ("mh_raam", "Rapid Access Addiction Medicine clinics (META:PHI)", "directory", "mental_health_addictions", load_raam, ""),
    ("mh_ywho", "Youth Wellness Hubs (Toronto)", "directory", "mental_health_addictions", load_ywho, ""),
    ("mh_scs", "Supervised consumption sites (Health Canada, Ontario)", "directory", "mental_health_addictions", load_scs, ""),
    ("dis_odsp_es", "ODSP Employment Supports providers", "directory", "disability", load_odsp_es,
     "Ontario open data, last updated 2023"),
    ("dis_sa_offices", "Social assistance offices (ODSP, Ontario Works, ACSD)", "directory", "disability", load_sa_offices, ""),
    ("ind_tor_orgs", "Indigenous service organizations (City of Toronto)", "directory", "indigenous", load_tor_indigenous_orgs, ""),
    ("emp_eoworks", "Employment Ontario service providers (WCG, eoworks.ca)", "directory", "employment", load_eoworks, ""),
    ("freehire_postings", "freehire Toronto job postings", "opportunity", "employment", load_freehire_postings, ""),
    ("tor_events", "City of Toronto festivals & events", "opportunity", "community_hub", load_tor_events, ""),
    ("tor_earlyon", "EarlyON Child and Family Centres (Toronto)", "directory", "child_family",
     lambda: load_toronto("tor_earlyon", "earlyon-child-and-family-centres"), "Daily refresh; includes hours where published"),
    ("tor_subsidized_housing", "Subsidized housing listings (Toronto)", "directory", "housing_shelter",
     lambda: load_toronto("tor_subsidized_housing", "subsidized-housing-listings", ["Subsidized Housing"]), ""),
    ("tor_wifi", "Free public Wi-Fi locations (Toronto)", "directory", "community_hub",
     lambda: load_toronto("tor_wifi", "city-of-toronto-free-public-wifi"), ""),
    ("tor_washrooms", "Public washrooms (City of Toronto)", "directory", "housing_shelter",
     lambda: load_toronto("tor_washrooms", "corporate-real-estate-management-portfolio-washrooms", ["CREM Public Washrooms"]), ""),
    ("tor_address_points", "Address points (City of Toronto) - geocoding reference", "reference", "", load_tor_address_points, ""),
    ("tor_neighbourhoods", "Neighbourhoods (City of Toronto, 158) - boundaries", "reference", "", load_tor_neighbourhoods, ""),
    ("osm_hours", "Opening hours from OpenStreetMap (Toronto)", "reference", "", load_osm_hours, "matched to listings by place and name"),
    # places to eat: a separate map, not help listings (need "" keeps them out of the directory)
    ("tor_dinesafe", "DineSafe: food premises and their inspections (Toronto Public Health)", "reference", "", load_tor_dinesafe,
     "the places to eat map; latest inspection per place"),
    ("tor_food_licences", "Eating, drinking and take-out food business licences (City of Toronto)", "reference", "",
     load_tor_food_licences, "what kind of place a food premises is"),
    ("osm_food", "Food and drink places in OpenStreetMap (Toronto)", "reference", "", load_osm_food,
     "kind, cuisine and opening hours for the places to eat map"),
    ("tor_wards", "City wards (City of Toronto, 25) - boundaries", "reference", "", load_tor_wards, ""),
    ("ttc_stops", "TTC stops and stations (TTC GTFS)", "reference", "", load_ttc_stops, "nearest station and stop for each place"),
    ("on_hospitals", "General hospital locations (Ontario)", "directory", "health",
     lambda: load_ontario("on_hospitals", "general-hospital-locations", lambda r: "english.csv" in r.get("url", "")), ""),
    ("on_physio", "Publicly funded physiotherapy clinics (Ontario)", "directory", "health",
     lambda: load_ontario("on_physio", "publicly-funded-physiotherapy-clinic-locations",
                          lambda r: r.get("format", "").upper() == "CSV" and "_fr" not in r.get("url", "")), ""),
    ("on_cymh", "Child and youth mental health services (Ontario)", "directory", "mental_health_addictions",
     lambda: load_ontario("on_cymh", "child-and-youth-mental-health-services", lambda r: "open_data" in r.get("url", "")),
     "2019 export"),
    ("on_indigenous_programs", "Indigenous Institute programs for in-demand careers", "opportunity", "indigenous",
     lambda: load_ontario("on_indigenous_programs", "indigenous-institute-programs-for-in-demand-careers", lambda r: r.get("format", "").upper() == "CSV"), ""),
    ("on_ihbhc", "Indigenous Healthy Babies Healthy Children program providers", "directory", "indigenous",
     lambda: load_ontario("on_ihbhc", "indigenous-healthy-babies-healthy-children-program", lambda r: "-en-" in r.get("url", "")), "2020"),
    ("on_security_training", "Security guard basic training providers (licensed agencies)", "opportunity", "education_training",
     lambda: load_ontario("on_security_training", "security-guard-and-private-investigator-basic-training-providers",
                          lambda r: "licensed-agencies-en" in r.get("url", "")), ""),
    ("on_wah_training", "Working at Heights approved training providers", "opportunity", "education_training",
     lambda: load_ontario("on_wah_training", "training-providers-for-working-at-heights", lambda r: "wah_public" in r.get("url", "") and r.get("url", "").endswith("_en.csv")), ""),
    ("navigi_on", "Navigi community services directory (Ontario export)", "directory", "many", load_navigi, ""),
    ("legal_cleo_specialty", "Specialty community legal clinics (CLEO directory)", "directory", "legal", load_cleo_specialty, ""),
    ("ind_tassc", "TASSC member agencies (Indigenous, Toronto)", "directory", "indigenous", load_tassc, ""),
    ("opp_triec", "TRIEC Mentoring Partnership partners", "directory", "settlement_newcomer", load_triec_partners, ""),
    ("inc_cra_tax_clinics", "CRA free tax clinics (Toronto, seasonal)", "directory", "income_financial", load_cra_tax_clinics, ""),
    ("mh_city_lines", "Crisis and support lines (City of Toronto list)", "directory", "mental_health_addictions", load_city_mh_lines, ""),
    ("on_salc_locations", "Seniors Active Living Centre locations (Ontario)", "directory", "community_hub",
     lambda: load_ontario("on_salc_locations", "seniors-active-living-centre-locations", lambda r: (r.get("format") or "").upper() == "CSV"), ""),
    ("adp_vendors", "Assistive Devices Program vendors: mobility, hearing and communication aids (Ontario)", "directory",
     "disability", load_adp_vendors, ""),
    ("tor_heat_relief", "Air-conditioned and cool spaces: Heat Relief Network (City of Toronto)", "directory", "community_hub",
     lambda: load_toronto("tor_heat_relief", "air-conditioned-and-cool-spaces-heat-relief-network"), "seasonal"),
    ("tor_ltc", "Long-term care homes (City of Toronto list)", "directory", "health",
     lambda: load_toronto("tor_ltc", "long-term-care-locations-city-operated"), ""),
    ("tor_sexual_health", "Sexual health clinics: locations, hours and services (Toronto Public Health)", "directory", "health",
     load_tor_sexual_health, "published 2019"),
    ("on_salc", "Seniors Active Living Centre programs (Ontario)", "directory", "community_hub",
     lambda: load_ontario("on_salc", "seniors-active-living-centres-programs-in-ontario", lambda r: "salc_funding_opendata_english" in r.get("url", "")), ""),
]

# Job / opportunity / directory data projects and APIs evaluated for reuse (Dec 2026).
# columns: name, kind, url, licence_or_terms, access, canada_coverage, commercial_use, tested, verdict
EXTERNAL_SOURCES = [
    ("Job Bank open data (ESDC)", "government dataset", "https://open.canada.ca/data/en/dataset/ea639e28-c0fc-48bf-b5dd-b8899bd43072",
     "Open Government Licence - Canada", "keyless monthly CSV", "All of Canada; NOC + wages", "yes",
     "Loaded: Nov 2026, 17,183 Ontario postings", "USE - backbone job feed; monthly, not real-time"),
    ("Company ATS public job-board APIs (Greenhouse, Lever, Ashby, Recruitee, Workable, SmartRecruiters, Personio, BambooHR, Breezy, Pinpoint, Rippling, Manatal, Teamtailor)", "employer APIs",
     "https://github.com/gilmetdinov/ats-job-boards", "Public endpoints, no key; board list MIT", "keyless",
     "Any employer on these ATSs; skew to tech/large firms", "yes (link to employer posting)",
     "Loaded: Canadian roles from top Greenhouse/Lever/Ashby/Recruitee boards", "USE for employer partners - add Toronto employers' boards"),
    ("gilmetdinov/ats-job-boards", "open-source list", "https://github.com/gilmetdinov/ats-job-boards",
     "MIT", "GitHub", "700 largest boards worldwide, few Canadian", "yes", "Read; used as board list",
     "USE as seed list; build own Toronto employer list"),
    ("freehire (strelov1/freehire)", "open-source aggregator + API", "https://github.com/strelov1/freehire",
     "Code MIT; data licence: keyless = personal/non-commercial; API plan $39/mo, Data plan $129/mo (from Dec 2026)",
     "keyless (non-commercial) / paid key", "31,200+ Toronto postings (Dec 2026)", "paid plan only",
     "Loaded (freehire_postings): Toronto postings, shown on the portal; LinkedIn/Indeed/Glassdoor/ZipRecruiter rows left out",
     "USE FOR RESEARCH - product use needs the API plan; or self-host the MIT code with your own sources"),
    ("openroles (datascry/openroles)", "open-source aggregator + dataset", "https://github.com/datascry/openroles",
     "Code MIT; data CC BY-SA 4.0 (share-alike)", "static JSON.gz (robots disallow /data/)", "Global ATS postings; Canadian share unknown",
     "yes, but derivatives must be CC BY-SA", "Data not on GitHub; site robots.txt disallows /data/. Its tenant lists drive our --ats-full crawl",
     "REFERENCE - same employer boards read directly via --ats-full"),
    ("Ever Jobs (ever-co/jobs)", "open-source aggregator (NestJS)", "https://github.com/ever-co/jobs",
     "MIT", "self-host", "160+ sources incl. Indeed, LinkedIn, Glassdoor scrapers", "code yes; many sources breach site ToS",
     "README reviewed", "CAUTION - use only its official-API adapters (Adzuna, Jooble, ATS boards); avoid scraper adapters"),
    ("Adzuna API", "commercial job API", "https://developer.adzuna.com/",
     "Free key for evaluation; commercial use needs licence; attribution required", "free key (register)", "Canada supported (country code ca)",
     "licence needed", "Loaded: 500 Toronto postings (10 of 25 test calls; cached)", "USE - add a card for 5,000 calls/month if needed"),
    ("Jooble REST API", "commercial job API", "https://jooble.org/api/about",
     "Key via registration; no public API terms found", "free key (register)", "Canada (ca.jooble.org)", "unclear - ask Jooble",
     "Loaded: 200 Toronto postings via ca.jooble.org (cached); 51k available", "USE - confirm reuse terms with Jooble before product use"),
    ("Careerjet API", "affiliate job API", "https://www.careerjet.com/partners/",
     "Affiliate programme; user IP + user agent required per call", "affiliate ID (register)", "Canada (en_CA)", "affiliate terms",
     "Wired (careerjet_toronto) - runs once CAREERJET_AFFID/USER_IP are in .env", "MAYBE - affiliate model suits job portals, less so case work"),
    ("Talent.com API", "commercial job API (Montreal-based)", "https://www.talent.com/docs/talent-api",
     "Partner terms", "partner key", "Strong Canadian coverage", "partner terms", "Not tested", "ASK - Canadian company, worth a partnership call"),
    ("Indeed", "job board", "https://docs.indeed.com/",
     "Publisher API retired (2023); partner-only programmes", "partner only", "Large", "no public route", "-", "SKIP - no open API; scraping breaches ToS"),
    ("LinkedIn / Glassdoor", "job boards", "https://www.linkedin.com/legal/user-agreement",
     "ToS prohibit scraping", "none", "Large", "no", "-", "SKIP"),
    ("Magnet / Outcome Campus Connect", "nonprofit job platform", "https://magnetnetwork.ca/",
     "Partnership", "partner", "Canada; student + youth focus", "partnership", "-", "PARTNER - best route to student/WIL postings"),
    ("Statistics Canada Web Data Service", "government API", "https://www.statcan.gc.ca/en/developers/wds",
     "Statistics Canada Open Licence", "keyless", "Job vacancies by economic region, NOC", "yes", "Not loaded", "USE for labour-market context, not listings"),
    ("211 API v2 (Findhelp)", "community services API", "https://data.211support.org/docs",
     "Data-sharing agreement", "key via agreement", "All Ontario services", "per agreement", "Tested: key required",
     "PARKED - project runs without 211 for now (decision Dec 2026)"),
    ("Open Referral HSDS + tools (ORServices, Ohana API)", "open standard + open-source software", "https://openreferral.org/",
     "Spec CC BY-SA; tools mostly open source", "self-host", "Format only (no data)", "yes", "Spec reviewed", "USE HSDS as the data model for any self-curated records"),
    ("Navigi (MCP connector)", "community services directory", "https://navigi.ca/",
     "Unknown", "MCP/API (terms unknown)", "Some Canadian communities", "unknown", "Not tested", "ASK - check Toronto coverage and terms"),
    ("nuAmple / Lemy", "nonprofit AI resource search", "https://village.ai/company/nuample1",
     "Free to frontline orgs", "embed widget", "Toronto pilot (Homeless Connect Toronto)", "partner", "Not tested", "PARTNER for AI search layer"),
]

# Where each source's own data comes from (Dec 2026 review). derived_211: yes / no / unknown.
# columns: origin, how_collected, verification, cadence, derived_211, evidence
PROVENANCE = {
    "tor_211_legacy": ("211 Toronto (Findhelp) database, taxonomy extract", "City pulled 23 topic searches from 211", "211 data curators", "Retired (2012-16)", "yes", "https://open.toronto.ca/dataset/wellbeing-youth-newcomer-settlement-services/"),
    "tor_shelter_occupancy": ("City Shelter Management Information System (SMIS)", "Operators record nightly occupancy in SMIS; City publishes 4 a.m. snapshot", "City administrative system", "Daily", "no", "https://open.toronto.ca/dataset/daily-shelter-overnight-service-occupancy-capacity/"),
    "tor_central_intake_calls": ("City Central Intake phone system", "Call-centre records", "Administrative", "Monthly", "no", "https://open.toronto.ca/dataset/central-intake-calls/"),
    "tor_shelter_flow": ("City SMIS", "Aggregated from shelter records", "Administrative", "Monthly", "no", "https://open.toronto.ca/dataset/toronto-shelter-system-flow/"),
    "tor_community_centres": ("City Social Development division", "City-maintained list of its 10 AOCCs", "City staff", "As available", "no", "https://open.toronto.ca/dataset/association-of-community-centres/"),
    "tor_libraries": ("Toronto Public Library", "TPL branch records", "TPL staff", "Annually", "no", "https://open.toronto.ca/dataset/library-branch-general-information/"),
    "tor_library_events": ("Toronto Public Library events system (BiblioCommons)", "Library staff post events", "TPL staff", "Continuous", "no", "https://open.toronto.ca/dataset/library-branch-programs-and-events-feed/"),
    "tor_child_care": ("City Children's Services licensing / funding records", "Administrative", "City staff", "Daily", "no", "https://open.toronto.ca/dataset/licensed-child-care-centres/"),
    "tor_youth_employment": ("City divisions' youth hiring counts", "Collected for a 2026 staff report", "City staff", "Annually", "no", "https://open.toronto.ca/dataset/youth-employment-programs/"),
    "tor_rec_registered": ("City recreation registration system (ActiveNet)", "Programs scheduled by Parks & Recreation", "City staff", "Weekly", "no", "https://open.toronto.ca/dataset/registered-programs-and-drop-in-courses-offering/"),
    "tor_rec_dropin": ("City recreation registration system (ActiveNet)", "Programs scheduled by Parks & Recreation", "City staff", "Weekly", "no", "https://open.toronto.ca/dataset/registered-programs-and-drop-in-courses-offering/"),
    "tor_rec_facilities": ("City recreation facility inventory", "Administrative", "City staff", "Weekly", "no", "https://open.toronto.ca/dataset/registered-programs-and-drop-in-courses-offering/"),
    "tor_dinesafe": ("Toronto Public Health (DineSafe inspection system)", "Every inspection of every food premises", "Public health inspectors", "Daily", "no", "https://open.toronto.ca/dataset/dinesafe/"),
    "tor_food_licences": ("Municipal Licensing and Standards", "Business licence records", "City staff", "Daily", "no", "https://open.toronto.ca/dataset/municipal-licensing-and-standards-business-licences-and-permits/"),
    "osm_food": ("OpenStreetMap", "Community-mapped places", "Volunteers", "Continuous", "no", "https://www.openstreetmap.org/copyright"),
    "tor_rec_locations": ("City recreation facility records", "Administrative", "City staff", "Weekly", "no", "https://open.toronto.ca/dataset/registered-programs-and-drop-in-courses-offering/"),
    "tor_events": ("City of Toronto events calendar", "Event organizers submit listings; City publishes", "City moderation", "Real-time", "no", "https://open.toronto.ca/dataset/festivals-events/"),
    "tor_earlyon": ("City Children's Services (EarlyON service system manager)", "Agencies report programs and hours to the City", "City consultants", "Daily", "no", "https://open.toronto.ca/dataset/earlyon-child-and-family-centres/"),
    "tor_subsidized_housing": ("City Housing Secretariat / social housing providers", "Provider building records", "City staff", "Annually", "no", "https://open.toronto.ca/dataset/subsidized-housing-listings/"),
    "tor_wifi": ("City facility inventory", "Administrative", "City staff", "As available", "no", "https://open.toronto.ca/dataset/city-of-toronto-free-public-wifi/"),
    "tor_washrooms": ("City Corporate Real Estate Management", "Facility records", "City staff", "As available", "no", "https://open.toronto.ca/dataset/corporate-real-estate-management-portfolio-washrooms/"),
    "tor_address_points": ("City One Address Repository", "Municipal addressing system", "City GIS", "Daily", "no", "https://open.toronto.ca/dataset/address-points-municipal-toronto-one-address-repository/"),
    "ind_tor_orgs": ("City 'Wellbeing Toronto' layer", "Compiled by the City; description says services 'provided by Aboriginal Organizations'; source system not stated", "Unknown", "Retired (c. 2020)", "unknown", "https://open.toronto.ca/dataset/wellbeing-toronto-aboriginal-service-organizations/"),
    "on_settlement_agencies": ("Ontario Newcomer Settlement Program funding records", "Ministry list of funded agencies", "Ministry", "Yearly", "no", "https://data.ontario.ca/dataset/newcomer-settlement-program"),
    "on_earlyon": ("Ontario Ministry of Education", "Service system managers report sites to the ministry", "Ministry", "Quarterly", "no", "https://data.ontario.ca/dataset/earlyon-child-and-family-centre-locations"),
    "on_es_providers_2019": ("Ontario MLITSD contract records (pre-IES)", "Ministry list of funded third-party providers", "Ministry", "Stopped 2019", "no", "https://data.ontario.ca/dataset/third-party-employment-service-providers"),
    "on_college_programs": ("Ontario Ministry of Colleges and Universities program approvals", "Administrative", "Ministry", "Yearly", "no", "https://data.ontario.ca/dataset/ontario-public-college-programs-postsecondary-field-of-study-table"),
    "on_hospitals": ("Ontario Ministry of Health", "Ministry list of general hospital sites", "Ministry", "As required", "no", "https://data.ontario.ca/dataset/general-hospital-locations"),
    "on_physio": ("Ontario Ministry of Health", "Ministry list of OHIP-funded clinics", "Ministry", "Monthly", "no", "https://data.ontario.ca/dataset/publicly-funded-physiotherapy-clinic-locations"),
    "on_cymh": ("Kids Help Phone 'Resources Around Me' database (2019 export)", "KHP's own resource team (iCarol software)", "KHP inclusion policy", "Stopped 2019", "no", "https://apps.kidshelpphone.ca/resourcesaroundme/about.html"),
    "on_indigenous_programs": ("Ontario Ministry of Colleges and Universities", "Ministry list of Indigenous Institute programs", "Ministry", "As required", "no", "https://data.ontario.ca/dataset/indigenous-institute-programs-for-in-demand-careers"),
    "on_ihbhc": ("Ontario MCCSS program records", "Ministry list of funded providers", "Ministry", "Stopped 2020", "no", "https://data.ontario.ca/dataset/indigenous-healthy-babies-healthy-children-program"),
    "on_security_training": ("Ontario Solicitor General (Private Security and Investigative Services)", "Registry of approved trainers", "Ministry", "As required", "no", "https://data.ontario.ca/dataset/security-guard-and-private-investigator-basic-training-providers"),
    "on_wah_training": ("Ontario Chief Prevention Officer approvals", "Registry of approved providers", "Ministry", "As required", "no", "https://data.ontario.ca/dataset/training-providers-for-working-at-heights"),
    "on_salc": ("Ontario Ministry for Seniors and Accessibility funding", "Funding allocations list", "Ministry", "Yearly", "no", "https://data.ontario.ca/dataset/seniors-active-living-centres-programs-in-ontario"),
    "dis_odsp_es": ("Ontario MCCSS Employment Supports Management System (SAMS)", "Administrative", "Ministry", "Stopped 2023", "no", "https://data.ontario.ca/dataset/ontario-disability-support-program-odsp-employment-supports-management-system"),
    "dis_sa_offices": ("Ontario MCCSS office locator", "Ministry office records", "Ministry", "Live", "no", "https://www.ontario.ca/page/social-assistance-office-locations"),
    "gov_serviceontario": ("ServiceOntario location system", "Government office records", "Ministry", "Live", "no", "https://www.ontario.ca/locations/serviceontario/all-locations"),
    "gov_service_canada": ("Service Canada (ESDC) office finder", "Government office records", "ESDC", "Live", "no", "https://offices.service.canada.ca/en"),
    "health_odhf": ("StatCan, compiled from CIHI and provincial health ministry lists", "Harmonised federal/provincial administrative lists", "StatCan", "v1.1 2020", "no", "https://www.statcan.gc.ca/en/lode/databases/odhf"),
    "edu_odef": ("StatCan, compiled from provincial education ministries", "Harmonised administrative lists", "StatCan", "v2.1 2022", "no", "https://www.statcan.gc.ca/en/lode/databases/odef"),
    "fed_jobbank": ("Employers posting directly on Job Bank, plus partner job boards' XML feeds", "Employer self-service and partner feeds; ESDC review", "ESDC posting rules", "Monthly export", "no", "https://www.jobbank.gc.ca/aboutus"),
    "ats_boards": ("Employers' own applicant tracking systems", "Read live from each employer's public job board API", "Employer-published", "Live", "no", "https://github.com/gilmetdinov/ats-job-boards"),
    "city_jobs": ("City of Toronto careers site (SAP SuccessFactors)", "City HR postings", "City HR", "Live", "no", "https://jobs.toronto.ca/jobsatcity/"),
    "adzuna_toronto": ("Adzuna aggregation of job boards and employer sites", "Crawled and partner-fed by Adzuna", "Adzuna dedupe", "Live (cached)", "no", "https://developer.adzuna.com/"),
    "on_child_care": ("Ontario Ministry of Education licensing records", "Ministry licensing system (CCLS), monthly snapshot", "Ministry", "Monthly", "no", "https://data.ontario.ca/dataset/licensed-child-care-facilities-in-ontario"),
    "org_ymca": ("YMCA of Greater Toronto's own website", "Read from schema.org details on each location page", "YMCA GTA", "Weekly crawl", "no", "https://www.ymcagta.org/find-a-y"),
    "adzuna_market": ("Adzuna statistics computed from its job ads", "Computed by Adzuna from advertised salaries and ad counts", "Adzuna", "Snapshot (cached)", "no", "https://developer.adzuna.com/docs/salary"),
    "jooble_toronto": ("Jooble aggregation (sources shown per posting, e.g. grabjobs, SuccessFactors, Workable)", "Crawled and partner-fed by Jooble", "Jooble", "Live (cached)", "no", "https://jooble.org/api/about"),
    "careerjet_toronto": ("Careerjet aggregation", "Crawled by Careerjet", "Careerjet", "Live", "no", "https://www.careerjet.com/partners/"),
    "freehire_toronto": ("freehire aggregation: 486 adapters over ATS platforms, aggregators, Telegram channels, LinkedIn", "Crawled by freehire", "Dedupe on stable key", "Live", "no", "https://github.com/strelov1/freehire"),
    "freehire_postings": ("freehire aggregation (see above); LinkedIn/Indeed/Glassdoor/ZipRecruiter rows dropped here", "Crawled by freehire", "Dedupe on stable key", "Live", "no", "https://freehire.me/docs/api"),
    "food_dailybread": ("Daily Bread Food Bank member-agency program records", "Daily Bread maintains its own member list and hours", "Daily Bread staff", "Live", "no", "https://www.dailybread.ca/need-food/"),
    "food_feedontario": ("Feed Ontario member food banks", "Members' details kept by Feed Ontario", "Feed Ontario", "Live", "no", "https://feedontario.ca/find-a-food-bank/"),
    "food_nyh_agencies": ("North York Harvest member-agency list", "Maintained by North York Harvest", "NYH staff", "Live", "no", "https://northyorkharvest.com/programs/agency-network/our-agencies/"),
    "legal_cleo_toronto": ("CLEO publication 'Getting Legal Help', compiled from Legal Aid Ontario clinic records", "Editorial publication", "CLEO editors", "As published", "no", "https://www.cleo.on.ca/en/publications/ontario/toronto-and-area"),
    "emp_eoworks": ("WCG (Toronto/York/Peel/Ottawa EO service system manager) contracted-provider records", "WCG publishes its own provider network", "WCG", "Live", "no", "https://eoworks.ca/about-us/service-providers/"),
    "mh_raam": ("META:PHI provincial network of RAAM clinics", "Clinics report to the network", "META:PHI", "Live", "no", "https://www.metaphi.ca/raam-clinics/"),
    "mh_ywho": ("Youth Wellness Hubs Ontario network sites", "Hub pages run by YWHO", "YWHO", "Live", "no", "https://youthhubs.ca/ywho-sites"),
    "mh_scs": ("Health Canada s.56.1 exemption register", "Regulatory record of authorized sites", "Health Canada", "As updated", "no", "https://www.canada.ca/en/health-canada/services/substance-use/supervised-consumption-sites/status-application.html"),
    "mh_city_lines": ("City of Toronto / Toronto Public Health resource page", "Editorial list by City staff (its 211 entry is excluded here)", "City staff", "As updated", "no", "https://www.toronto.ca/community-people/health-wellness-care/health-programs-advice/mental-health-resources/"),
    "navigi_on": ("HelpSeeker directory: listings traced to organizations' own websites or public registries (CRA charities, corporate registries); some community directories", "Collected by HelpSeeker over several years; does not copy other directories", "Verified 2022-2026; websites checked Mar 2026; confidence level per listing", "Per export", "no", "https://navigi.ca/about-the-data/"),
    "legal_cleo_specialty": ("CLEO publication compiled from Legal Aid Ontario specialty clinic records", "Editorial publication", "CLEO editors", "As published", "no", "https://www.cleo.on.ca/en/publications/ontario/specialty-community-legal-clinics"),
    "ind_tassc": ("TASSC's own member list", "Published by the coalition", "TASSC", "Live", "no", "https://tassc.ca/?page_id=38"),
    "opp_triec": ("TRIEC Mentoring Partnership's partner list", "Published by the program", "TRIEC", "Live", "no", "https://www.mentoringpartnership.ca/about-us/community-partners/"),
    "inc_cra_tax_clinics": ("CRA Community Volunteer Income Tax Program clinic registrations", "Community organizations register clinics with CRA", "CRA", "Seasonal", "no", "https://www.canada.ca/en/revenue-agency/services/tax/individuals/community-volunteer-income-tax-program/need-a-hand-complete-your-tax-return.html"),
}


ACCESS_ATTEMPTS = [
    ("211 API v2 (data.211support.org)", "key_required",
     "Public docs (v2.1.5, Sept 2026). Unauthenticated calls return 'API key not provided'. Keys via data-sharing agreement with Findhelp.",
     "https://data.211support.org/docs"),
    ("211 public website (211ontario.ca -> on.211.ca)", "blocked",
     "robots.txt disallows AI crawlers. No records fetched.",
     "https://on.211.ca/robots.txt"),
    ("211 Ontario developer portal (api211.portal.azure-api.net)", "gone",
     "Domain no longer resolves.", "https://api211.portal.azure-api.net/"),
    ("Findhelp data sharing (CSV, widgets, Power BI)", "partnership",
     "Offered on request via 'Let's talk' / data@findhelp.ca.", "https://www.findhelp.ca/data-sharing/"),
    ("Ontario: Employment Ontario (EO) service providers", "not_public",
     "Catalogue entry 'under review'; no download.", "https://data.ontario.ca/dataset/employment-ontario-eo-service-providers"),
    ("Ontario: Literacy and Basic Skills (LBS) program", "not_public",
     "Catalogue entry 'under review'.", "https://data.ontario.ca/dataset/literacy-and-basic-skills-lbs-program"),
    ("Ontario: Inventory of Community Health Centres", "not_public",
     "Catalogue entry 'under review'.", "https://data.ontario.ca/dataset/inventory-of-community-health-centres-chcs"),
    ("Ontario: Violence Against Women shelter occupancy", "not_public",
     "Catalogue entry 'under review'.", "https://data.ontario.ca/dataset/violence-against-women-occupancy"),
    ("Toronto: Daily Bread food bank client visits", "retired",
     "Retired 2017; aggregate counts only, no locations.", "https://open.toronto.ca/dataset/daily-bread-food-banks-client-visits-by-month/"),
    ("Toronto: Drop-in locations (TDIN members)", "not_collected",
     "Legacy .xls from 2019 (needs xlrd); stale.", "https://open.toronto.ca/dataset/drop-in-locations-toronto-drop-in-network-members-tdin/"),
    ("Ontario: Ministry of Health service provider locations", "not_collected",
     "Web search tool only, no bulk download.", "https://data.ontario.ca/dataset/ministry-of-health-service-provider-locations-mohserlo"),
    ("Employment Ontario site pages (ontario.ca/locations/employment-training)", "gone",
     "Location pages now 404 and redirect to the Employment Ontario overview page.", "https://www.ontario.ca/page/employment-ontario"),
    ("ontario.ca Employment Ontario location pages (/locations/employment-training/...)", "excluded",
     "Records carry a 211 'RecordOwner' and 211 field names: 211-derived; excluded while the project runs without 211. WCG's eoworks.ca list used instead.",
     "https://www.ontario.ca/page/employment-ontario"),
    ("FEATS employment-site locator", "excluded",
     "Hosted by Findhelp (the 211 operator); excluded while the project runs without 211.", "https://feat.findhelp.ca/"),
    ("thehealthline.ca / Toronto Central Healthline", "excluded",
     "Listings are drawn from 211 databases; excluded while the project runs without 211.", "https://www.torontocentralhealthline.ca/"),
    ("Legal Aid Ontario 'Find a legal clinic'", "not_collected",
     "Map-only finder with no list endpoint; CLEO's published directory used instead.", "https://www.legalaid.on.ca/legal-clinics/"),
    ("Alliance for Healthier Communities 'Find a Centre' (CHCs)", "not_collected",
     "No data endpoint found; robots crawl-delay 10s. Ask the Alliance for a list.", "https://www.allianceon.org/find-centre"),
    ("Ontario Public Service jobs (gojobs.gov.on.ca)", "not_collected",
     "Search is an ASP.NET form; /alljobs.aspx disallowed by robots.txt. No feed found.", "https://www.gojobs.gov.on.ca/"),
    ("Workday career sites (banks, hospitals, universities: RBC, TD, CIBC, BMO...)", "blocked",
     "robots.txt disallows the career-site paths (e.g. RBC) and the public job API answered 429 Too Many Requests on the first call. Not crawled; reach these jobs via employers or a licensed aggregator.",
     "https://rbc.wd3.myworkdayjobs.com/robots.txt"),
    ("Volunteer Toronto opportunity search", "blocked",
     "Behind a Cloudflare bot challenge (403). Not bypassed; ask Volunteer Toronto for a feed.", "https://www.volunteertoronto.ca/"),
    ("Idealist volunteer listings API", "partnership",
     "Partner-only API (inquiry form); no self-serve key.", "https://idealist.org/en/open-network-api"),
    ("Mental health & addictions service directories (ConnexOntario etc.)", "not_collected",
     "No open dataset or public API found.", "https://www.connexontario.ca/"),
]

# Fields documented for the 211 API v2 (search/detail), grouped.
API211_FIELDS = {
    "identity": "OfficialName,AlternateName,ParentAgency,RecordOwner,AgencyStatus,LegalStatus,YearIncorporated",
    "location": "PhysicalAddress1,PhysicalCity,PhysicalPostalCode,Latitude,Longitude,CoverageArea,CoverageAreaText",
    "contact": "PhoneNumbers,EmailAddressMain,WebsiteAddress,Contacts,Facebook,Instagram,LinkedIn",
    "service": "AgencyDescription,TaxonomyTerms,TaxonomyCodes,Categories,LanguagesOffered,DisabilitiesAccess,HoursOfOperation,FeeStructureSource,PaymentMethods",
    "eligibility": "Eligibility,EligibilityAdult,EligibilityChild,EligibilityFamily,EligibilityFemale,EligibilityMale,EligibilityTeen,MinAge,MaxAge,Custom_Elig by Family Comp,Custom_Elig by Gender,Custom_Elig by Target Pop",
    "referral": "ApplicationProcess,DocumentsRequired,AvailableForReferral,IsLinkOnly",
    "availability": "CapacityType,ServiceCapacity,NormalWaitTime,TemporaryMessage,TemporaryMessageExpires,Custom_Bed Count,Custom_OF Bed Count,ServiceNotAlwaysAvailability",
    "quality": "UpdatedOn,LastVerifiedOn,LastVerifiedByName,LastVerificationApprovedBy,CurrentWorkflowStepCode",
    "search_features": "proximity,coverage,keyword,taxonomy match,AI embedding match,natural-language (beta),age filter,language filter,UpdatedOn incremental sync,GeoJSON,EN/FR,1000 per page",
}


def parse_args(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--only", help="comma-separated source ids to (re)collect; others are left as they are")
    p.add_argument("--skip", help="comma-separated source ids to leave out of this run")
    p.add_argument("--include-211", action="store_true",
                   help="also load the City's 2012-16 extract of 211 Toronto records (off by default)")
    p.add_argument("--ats-known", action="store_true",
                   help="ats_boards: re-read only the boards that had Canadian roles in the last crawl (minutes, not an hour)")
    p.add_argument("--ats-full", action="store_true",
                   help="crawl every live employer board in the openroles tenant lists (slow: ~20k requests)")
    p.add_argument("--ats-add", help="ats_boards: the boards known from the last crawl, plus every live board on these "
                   "platforms (comma-separated, e.g. bamboohr,breezy) from the openroles tenant lists")
    p.add_argument("--jobbank-months", type=int, default=6, help="months of Job Bank history (default 6)")
    p.add_argument("--list", action="store_true", help="list source ids and exit")
    return p.parse_args(argv)


def main(argv=None) -> int:
    global ARGS
    ARGS = parse_args(argv)
    if ARGS.list:
        for s in SOURCES:
            print(f"{s[0]:28} {s[1]}")
        return 0
    only = set(filter(None, (ARGS.only or "").split(",")))
    skip = set(filter(None, (ARGS.skip or "").split(",")))
    DB.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB)
    con.execute("""CREATE TABLE IF NOT EXISTS sources(
        source_id TEXT PRIMARY KEY, name TEXT, category TEXT, needs TEXT,
        publisher TEXT, licence TEXT, landing_url TEXT, download_url TEXT,
        update_frequency TEXT, publisher_last_updated TEXT, retired INTEGER,
        raw_table TEXT, row_count INTEGER, fetched_at TEXT, status TEXT, notes TEXT)""")
    if not ARGS.include_211:  # project decision: run without 211
        con.execute("DROP TABLE IF EXISTS raw_tor_211_legacy")
        con.execute("DELETE FROM sources WHERE source_id='tor_211_legacy'")
    known = {s[0] for s in SOURCES}
    con.execute(f"DELETE FROM sources WHERE source_id NOT IN ({','.join('?' * len(known))})", sorted(known))
    con.commit()  # never hold a write open while a loader runs: loaders write to the database too
    for sid, name, cat, needs, loader, notes in SOURCES:
        if (only and sid not in only) or sid in skip:
            continue
        if sid == "tor_211_legacy" and not ARGS.include_211:
            continue
        print(f"-> {sid} ...", end=" ", flush=True)
        t0 = time.time()
        try:
            df, info = loader()
            if df is None or len(df.columns) == 0:
                raise SkipSource("no rows returned")
            df = clean_cols(df)
            table = f"raw_{sid}"
            df.to_sql(table, con, if_exists="replace", index=False)
            note = "; ".join(x for x in [notes, info.get("notes_extra", "")] if x)
            con.execute("DELETE FROM sources WHERE source_id=?", (sid,))
            con.execute("INSERT INTO sources VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
                sid, name, cat, needs, info["publisher"], info["licence"], info["landing_url"],
                info["download_url"], info["update_frequency"], info["publisher_last_updated"],
                int(info["retired"]), table, len(df), NOW, "loaded", note))
            print(f"{len(df)} rows ({time.time() - t0:.0f}s)")
        except SkipSource as e:
            con.execute("DELETE FROM sources WHERE source_id=?", (sid,))
            con.execute("INSERT INTO sources(source_id,name,category,needs,fetched_at,status,notes) VALUES(?,?,?,?,?,?,?)",
                        (sid, name, cat, needs, NOW, "skipped", str(e)))
            print("skipped:", e)
        except Exception as e:  # record failures instead of stopping
            con.execute("DELETE FROM sources WHERE source_id=?", (sid,))
            con.execute("INSERT INTO sources(source_id,name,category,needs,fetched_at,status,notes) VALUES(?,?,?,?,?,?,?)",
                        (sid, name, cat, needs, NOW, "failed", f"{type(e).__name__}: {e}"[:500]))
            print("FAILED", type(e).__name__, e)
        con.commit()

    con.execute("DROP TABLE IF EXISTS access_attempts")
    con.execute("CREATE TABLE access_attempts(route TEXT, result TEXT, detail TEXT, url TEXT, checked_on TEXT)")
    con.executemany("INSERT INTO access_attempts VALUES(?,?,?,?,?)",
                    [(*a, "2026-12-06") for a in ACCESS_ATTEMPTS])
    con.execute("DROP TABLE IF EXISTS external_sources")
    con.execute("""CREATE TABLE external_sources(name TEXT, kind TEXT, url TEXT, licence_or_terms TEXT,
        access TEXT, canada_coverage TEXT, commercial_use TEXT, tested TEXT, verdict TEXT)""")
    con.executemany("INSERT INTO external_sources VALUES(?,?,?,?,?,?,?,?,?)", EXTERNAL_SOURCES)
    con.execute("DROP TABLE IF EXISTS provenance")
    con.execute("CREATE TABLE provenance(source_id TEXT PRIMARY KEY, origin TEXT, how_collected TEXT, verification TEXT, cadence TEXT, derived_211 TEXT, evidence TEXT)")
    con.executemany("INSERT INTO provenance VALUES(?,?,?,?,?,?,?)", [(k, *v) for k, v in PROVENANCE.items()])
    con.execute("DROP TABLE IF EXISTS api211_fields")
    con.execute("CREATE TABLE api211_fields(field_group TEXT, field TEXT)")
    con.executemany("INSERT INTO api211_fields VALUES(?,?)",
                    [(g, f) for g, fs in API211_FIELDS.items() for f in fs.split(",")])
    con.commit()
    con.close()
    print("done ->", DB)
    return 0


if __name__ == "__main__":
    sys.exit(main())
