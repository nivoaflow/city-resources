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
import html
import io
import json
import os
import re
import sqlite3
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent
RAW = ROOT / "data" / "raw"
DB = ROOT / "data" / "city_resources.db"
UA = {"User-Agent": "city-resources-research/0.1 (open data collection)"}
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


def _ats_jobs(platform: str, token: str, api_url: str) -> list[dict]:
    """Read one company's public job board (keyless ATS endpoint) and keep Canadian roles."""
    out = []
    if platform == "personio":
        root = ET.fromstring(http_bytes(api_url, 60))
        for p in root.iter("position"):
            offices = [p.findtext("office")] + [o.text for o in p.findall("additionalOffices/office")]
            out.append((p.findtext("name"), "; ".join(o for o in offices if o), None, p.findtext("createdAt"), None))
        data = {}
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
                        "remote" if j.get("telecommuting") else None))
    elif platform == "smartrecruiters":
        for j in data.get("content", []):
            l = j.get("location") or {}
            loc = l.get("fullLocation") or ", ".join(x for x in [l.get("city"), l.get("region"), l.get("country")] if x)
            if str(l.get("country")).lower() == "ca" and "canada" not in loc.lower():
                loc += ", Canada"
            out.append((j.get("name"), loc, f"https://jobs.smartrecruiters.com/{token}/{j.get('id')}",
                        j.get("releasedDate"), "remote" if l.get("remote") else ("hybrid" if l.get("hybrid") else None)))
    elif platform == "greenhouse":
        for j in data.get("jobs", []):
            out.append((j.get("title"), (j.get("location") or {}).get("name"), j.get("absolute_url"),
                        j.get("updated_at"), None))
    elif platform == "lever":
        for j in data if isinstance(data, list) else []:
            c = j.get("categories") or {}
            out.append((j.get("text"), c.get("location"), j.get("hostedUrl"),
                        dt.datetime.fromtimestamp(j.get("createdAt", 0) / 1000).isoformat()[:10],
                        j.get("workplaceType")))
    elif platform == "ashby":
        for j in data.get("jobs", []):
            out.append((j.get("title"), j.get("location"), j.get("jobUrl"), j.get("publishedAt"),
                        j.get("workplaceType")))
    elif platform == "recruitee":
        for j in data.get("offers", []):
            out.append((j.get("title"), j.get("location") or j.get("city"), j.get("careers_url"),
                        j.get("published_at") or j.get("created_at"), "remote" if j.get("remote") else None))
    rows = []
    for title, loc, url, posted, mode in out:
        if loc and (CANADA_LOC.search(str(loc)) or re.search(r"\bON\b", str(loc))):
            rows.append(dict(platform=platform, company_token=token, title=title, location=loc,
                             url=url, posted=str(posted)[:10] if posted else None, work_mode=mode,
                             is_toronto=int(bool(re.search(r"toronto", str(loc), re.I)))))
    return rows


def load_ats_boards():
    """Company career boards read via each ATS's keyless public API.

    Default: the 700 largest boards listed in gilmetdinov/ats-job-boards (MIT), all 7 platforms.
    --ats-full: also every board marked live in datascry/openroles' tenant lists
    (data CC BY-SA 4.0; used only to discover board tokens) for the single-request platforms."""
    lst = "https://raw.githubusercontent.com/gilmetdinov/ats-job-boards/main/data/all.csv"
    b = http_bytes(lst)
    save_raw("ats_boards", "all.csv", b)
    seed = read_csv_bytes(b)
    boards = {(r.platform.lower(), r.token) for r in seed.itertuples()}
    note = f"{len(boards)} seed boards (gilmetdinov/ats-job-boards)"
    if ARGS.ats_full:
        extra = 0
        for plat in ["greenhouse", "lever", "ashby", "recruitee", "workable"]:
            t = http_bytes(f"https://raw.githubusercontent.com/datascry/openroles/main/data/tenants/{plat}.json")
            save_raw("ats_boards", f"openroles_tenants_{plat}.json", t)
            for x in json.loads(t):
                if x.get("status") == "live" and (plat, x["slug"]) not in boards:
                    boards.add((plat, x["slug"]))
                    extra += 1
        note += f" + {extra} live boards from openroles tenant lists (CC BY-SA 4.0, token discovery only)"
    boards = sorted(boards)
    rows, failed, done = [], 0, 0
    workers = 6 if ARGS.ats_full else 4

    def work(pt):
        plat, token = pt
        time.sleep(0.25 if plat != "workable" else 1.0)
        try:
            return _ats_jobs(plat, token, _ats_api_url(plat, token))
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
    df = pd.DataFrame(rows)
    info = {
        "landing_url": "https://github.com/gilmetdinov/ats-job-boards",
        "download_url": f"{len(boards)} boards via Greenhouse/Lever/Ashby/Recruitee/Workable/SmartRecruiters/Personio public APIs",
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


ARGS = argparse.Namespace(ats_full=False, jobbank_months=6, include_211=False)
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
        "ashby": f"https://api.ashbyhq.com/posting-api/job-board/{token}",
        "recruitee": f"https://{token}.recruitee.com/api/offers/",
        "workable": f"https://apply.workable.com/api/v1/widget/accounts/{token}",
        "smartrecruiters": f"https://api.smartrecruiters.com/v1/companies/{token}/postings?limit=100",
        "personio": f"https://{token}.jobs.personio.de/xml?language=en",
    }[platform]


def load_adzuna():
    aid, akey = env("ADZUNA_APP_ID"), env("ADZUNA_APP_KEY")
    if not (aid and akey):
        raise SkipSource("no key: set ADZUNA_APP_ID and ADZUNA_APP_KEY in .env (free at developer.adzuna.com)")
    rows = []
    for p in range(1, int(env("ADZUNA_MAX_PAGES") or 20) + 1):
        q = urllib.parse.urlencode({"app_id": aid, "app_key": akey, "where": "Toronto, Ontario",
                                    "results_per_page": 50, "content-type": "application/json"})
        res = json.loads(http_bytes(f"https://api.adzuna.com/v1/api/jobs/ca/search/{p}?{q}")).get("results", [])
        if not res:
            break
        for r in res:
            rows.append(dict(id=r.get("id"), title=strip_tags(r.get("title")), company=(r.get("company") or {}).get("display_name"),
                             location=(r.get("location") or {}).get("display_name"), category=(r.get("category") or {}).get("label"),
                             created=r.get("created"), salary_min=r.get("salary_min"), salary_max=r.get("salary_max"),
                             contract_time=r.get("contract_time"), url=r.get("redirect_url"),
                             latitude=r.get("latitude"), longitude=r.get("longitude")))
        time.sleep(1)
    return pd.DataFrame(rows), info_for("https://developer.adzuna.com/", "api.adzuna.com/v1/api/jobs/ca/search",
                                        "Adzuna API terms (attribution 'Jobs by Adzuna'; commercial use needs licence)",
                                        "Live (on each run)", "Adzuna", "Toronto, up to ADZUNA_MAX_PAGES x 50")


def load_jooble():
    key = env("JOOBLE_API_KEY")
    if not key:
        raise SkipSource("no key: set JOOBLE_API_KEY in .env (register at jooble.org/api/about)")
    rows = []
    for p in range(1, int(env("JOOBLE_MAX_PAGES") or 20) + 1):
        b = http_post(f"https://jooble.org/api/{key}", json.dumps({"keywords": "", "location": "Toronto, ON", "page": str(p)}).encode(),
                      {"Content-Type": "application/json"})
        jobs = json.loads(b).get("jobs", [])
        if not jobs:
            break
        for r in jobs:
            rows.append(dict(id=r.get("id"), title=strip_tags(r.get("title")), company=r.get("company"), location=r.get("location"),
                             salary=r.get("salary"), type=r.get("type"), source=r.get("source"), updated=r.get("updated"),
                             url=r.get("link"), snippet=strip_tags(r.get("snippet"))[:500]))
        time.sleep(1)
    return pd.DataFrame(rows), info_for("https://jooble.org/api/about", "jooble.org/api/{key}", "Jooble API (confirm reuse terms with Jooble)",
                                        "Live (on each run)", "Jooble", "Toronto, up to JOOBLE_MAX_PAGES")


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
    t = http_bytes(url).decode("utf-8", "replace")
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
    ("adzuna_toronto", "Adzuna job postings (Toronto)", "opportunity", "employment", load_adzuna, "Needs ADZUNA_APP_ID/ADZUNA_APP_KEY"),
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
]

# Job / opportunity / directory data projects and APIs evaluated for reuse (Dec 2026).
# columns: name, kind, url, licence_or_terms, access, canada_coverage, commercial_use, tested, verdict
EXTERNAL_SOURCES = [
    ("Job Bank open data (ESDC)", "government dataset", "https://open.canada.ca/data/en/dataset/ea639e28-c0fc-48bf-b5dd-b8899bd43072",
     "Open Government Licence - Canada", "keyless monthly CSV", "All of Canada; NOC + wages", "yes",
     "Loaded: Nov 2026, 17,183 Ontario postings", "USE - backbone job feed; monthly, not real-time"),
    ("Company ATS public job-board APIs (Greenhouse, Lever, Ashby, Recruitee, Workable, SmartRecruiters, Personio)", "employer APIs",
     "https://github.com/gilmetdinov/ats-job-boards", "Public endpoints, no key; board list MIT", "keyless",
     "Any employer on these ATSs; skew to tech/large firms", "yes (link to employer posting)",
     "Loaded: Canadian roles from top Greenhouse/Lever/Ashby/Recruitee boards", "USE for employer partners - add Toronto employers' boards"),
    ("gilmetdinov/ats-job-boards", "open-source list", "https://github.com/gilmetdinov/ats-job-boards",
     "MIT", "GitHub", "700 largest boards worldwide, few Canadian", "yes", "Read; used as board list",
     "USE as seed list; build own Toronto employer list"),
    ("freehire (strelov1/freehire)", "open-source aggregator + API", "https://github.com/strelov1/freehire",
     "Code MIT; data licence: keyless = personal/non-commercial; API plan $39/mo, Data plan $129/mo (from Dec 2026)",
     "keyless (non-commercial) / paid key", "31,200+ Toronto postings (Dec 2026)", "paid plan only",
     "Tested: Toronto facets; some mis-geocoding; some sources are LinkedIn",
     "OPTIONAL - self-host the MIT code with your own sources, or pay for API; check provenance of LinkedIn-sourced rows"),
    ("openroles (datascry/openroles)", "open-source aggregator + dataset", "https://github.com/datascry/openroles",
     "Code MIT; data CC BY-SA 4.0 (share-alike)", "static JSON.gz (robots disallow /data/)", "Global ATS postings; Canadian share unknown",
     "yes, but derivatives must be CC BY-SA", "Not downloaded (robots.txt)", "REFERENCE - good architecture; share-alike licence constrains reuse"),
    ("Ever Jobs (ever-co/jobs)", "open-source aggregator (NestJS)", "https://github.com/ever-co/jobs",
     "MIT", "self-host", "160+ sources incl. Indeed, LinkedIn, Glassdoor scrapers", "code yes; many sources breach site ToS",
     "README reviewed", "CAUTION - use only its official-API adapters (Adzuna, Jooble, ATS boards); avoid scraper adapters"),
    ("Adzuna API", "commercial job API", "https://developer.adzuna.com/",
     "Free key for evaluation; commercial use needs licence; attribution required", "free key (register)", "Canada supported (country code ca)",
     "licence needed", "Wired (adzuna_toronto) - runs once ADZUNA_APP_ID/KEY are in .env", "TRY - register a free key for the pilot"),
    ("Jooble REST API", "commercial job API", "https://jooble.org/api/about",
     "Key via registration; no public API terms found", "free key (register)", "Canada (ca.jooble.org)", "unclear - ask Jooble",
     "Wired (jooble_toronto) - runs once JOOBLE_API_KEY is in .env", "TRY after confirming terms"),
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
    p.add_argument("--ats-full", action="store_true",
                   help="crawl every live employer board in the openroles tenant lists (slow: ~20k requests)")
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
    for sid, name, cat, needs, loader, notes in SOURCES:
        if (only and sid not in only) or sid in skip:
            continue
        if sid == "tor_211_legacy" and not ARGS.include_211:
            continue
        print(f"-> {sid} ...", end=" ", flush=True)
        t0 = time.time()
        try:
            df, info = loader()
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
