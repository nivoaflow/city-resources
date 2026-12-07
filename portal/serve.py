"""Local portal for counsellors: search Toronto services, jobs and programs, and see data stats.

Reads data/city_resources.db (read-only). No dependencies beyond the Python standard library.
Run:  python -I portal/serve.py   then open http://127.0.0.1:8765
"""
from __future__ import annotations

import json
import math
import re
import sqlite3
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # -I leaves the script folder off the path
from hours import DAYS, parse_hours  # noqa: E402

HERE = Path(__file__).resolve().parent
DB = Path(sys.argv[2]) if len(sys.argv) > 2 else HERE.parent / "data" / "city_resources.db"  # optional: another copy of the database
PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
SERVICE_COLS = ("service_id, name, program, need, also_needs, address, city, postal_code, latitude, longitude, phone, "
                "website, email, contact_source, description, languages, cost, tags, hours, hours_source, eligibility, application, source_id, last_updated, record_current, "
                "website_status, has_availability, available_units")
_local = threading.local()
_addr_index = None
_addr_lock = threading.Lock()


def service_cols():
    """the columns the portal reads; any the database does not have yet come back empty."""
    have = {r[1] for r in db().execute("pragma table_info(services)")}
    return ", ".join(c if c in have else f"NULL as {c}" for c in (x.strip() for x in SERVICE_COLS.split(",")))


def db():
    if not hasattr(_local, "con"):
        _local.con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, check_same_thread=False)
        _local.con.row_factory = sqlite3.Row
    return _local.con


def has(table):
    return db().execute("select 1 from sqlite_master where name=?", (table,)).fetchone() is not None


SUFFIX = {"street": "st", "avenue": "ave", "road": "rd", "boulevard": "blvd", "drive": "dr", "crescent": "cres",
          "court": "crt", "place": "pl", "parkway": "pkwy", "square": "sq", "terrace": "terr", "east": "e",
          "west": "w", "north": "n", "south": "s"}


def street_key(addr):
    if not isinstance(addr, str):
        return None
    a = addr.lower().replace(".", " ")
    a = re.sub(r"^\s*(?:suite|unit|ste|apt|room|floor|fl|#)\s*[\w-]+\s*,?\s*", "", a)  # "Suite 106, 245 Fairview Mall Dr"
    a = re.split(r",|\b(?:suite|unit|ste|floor|fl|room|apt)\b|#", a)[0]
    m = re.match(r"\s*(?:\d+[a-z]?\s*-\s*)?(\d+)[a-z]?\s+(.+)", a)
    if not m:
        return None
    words = [SUFFIX.get(w, w) for w in re.findall(r"[a-z0-9']+", m.group(2))]
    words = [w for w in words if w not in ("toronto", "ontario", "on", "canada")]
    return f"{m.group(1)} {' '.join(words)}" if words else None


def address_index():
    """street key -> (lat, lng), from the City's address points (built once, on first use)."""
    global _addr_index
    with _addr_lock:
        if _addr_index is None:
            idx = {}
            if has("raw_tor_address_points"):
                cols = [r[1] for r in db().execute("pragma table_info(raw_tor_address_points)")]
                n = next((c for c in cols if c in ("address_number", "lo_num")), None)
                s = next((c for c in cols if c in ("linear_name_full", "linear_name_full_legal")), None)
                if n and s:
                    for num, st, g in db().execute(f"select {n}, {s}, geometry from raw_tor_address_points"):
                        k = street_key(f"{num} {st}")
                        if k and k not in idx:
                            try:
                                c = json.loads(g)["coordinates"]
                                while isinstance(c[0], list):
                                    c = c[0]
                                idx[k] = (float(c[1]), float(c[0]))
                            except Exception:
                                pass
            _addr_index = idx
    return _addr_index


_fsa = None


def fsa_centroids():
    """first three postal characters -> median position of services there (good enough to sort by distance).
    Median, and only points inside the Toronto area, so one badly placed listing can't move a whole area."""
    global _fsa
    if _fsa is None:
        pts = {}
        for pc, la, lo in db().execute(
                "select upper(substr(replace(postal_code,' ',''),1,3)), latitude, longitude from services "
                "where postal_code is not null and latitude between 43.4 and 44.1 and longitude between -80.0 and -78.8"):
            pts.setdefault(pc, []).append((la, lo))
        med = lambda v: sorted(v)[len(v) // 2]
        _fsa = {k: (med([a for a, _ in v]), med([b for _, b in v])) for k, v in pts.items() if len(v) >= 2}
    return _fsa


def locate(q):
    try:
        if q.get("lat") and q.get("lon"):
            return (float(q["lat"]), float(q["lon"]))
    except ValueError:
        pass
    near = (q.get("near") or "").strip()
    if not near:
        return None
    pc = re.fullmatch(r"(?i)\s*([a-z]\d[a-z])\s*(\d[a-z]\d)?\s*", near)
    if pc:
        return fsa_centroids().get(pc.group(1).upper())
    return address_index().get(street_key(near))


def km(a, b):
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(h))


def source_meta():
    if not hasattr(_local, "meta"):
        meta = {r["source_id"]: dict(r) for r in db().execute(
            "select s.source_id, s.name, s.publisher, s.licence, s.landing_url, p.origin, p.derived_211, f.freshness "
            "from sources s left join provenance p using(source_id) left join source_freshness f using(source_id)")}
        _local.meta = meta
    return _local.meta


def link_map():
    """website -> (status, homepage) from the link checker, so moved pages go to the homepage and dead ones are hidden."""
    if not hasattr(_local, "links"):
        _local.links = {r[0]: (r[1], r[2]) for r in db().execute(
            "select website, status, last_detail from link_status")} if has("link_status") else {}
    return _local.links


def fix_link(url):
    if not url:
        return None
    u = url if url.startswith(("http", "mailto:")) else "https://" + url
    status, detail = link_map().get(u, (None, None))
    if status == "page moved" and detail:
        return detail
    if status in ("dead", "unreachable"):
        return None
    return u


SOURCE_LABEL = {
    "navigi_on": "Navigi, a community services directory", "emp_eoworks": "Employment Ontario (WCG Services)",
    "mh_raam": "META:PHI addiction medicine clinics", "tor_libraries": "Toronto Public Library",
    "on_cymh": "the Government of Ontario's mental health services list", "on_child_care": "the Government of Ontario's licensed child care list",
    "edu_odef": "Statistics Canada", "health_odhf": "Statistics Canada", "org_ymca": "the YMCA of Greater Toronto website",
    "food_dailybread": "Daily Bread Food Bank", "food_feedontario": "Feed Ontario", "food_nyh_agencies": "North York Harvest Food Bank",
    "legal_cleo_toronto": "CLEO (Community Legal Education Ontario)", "legal_cleo_specialty": "CLEO (Community Legal Education Ontario)",
    "gov_service_canada": "Service Canada", "gov_serviceontario": "ServiceOntario", "mh_ywho": "Youth Wellness Hubs Ontario",
    "ind_tassc": "TASSC (Toronto Aboriginal Support Services Council)", "opp_triec": "TRIEC Mentoring Partnership",
    "mh_scs": "Health Canada", "dis_sa_offices": "the Government of Ontario",
}


def source_label(source_id, meta):
    if source_id in SOURCE_LABEL:
        return SOURCE_LABEL[source_id]
    pub = meta.get("publisher") or ""
    if source_id.startswith("tor_"):
        return "the City of Toronto" + (f" ({pub})" if pub and "toronto" not in pub.lower() else "")
    if source_id.startswith("on_"):
        return "the Government of Ontario"
    return pub or meta.get("name") or "a public source"


OPEN_LICENCE = re.compile(r"(?i)open[- ](government|data)|open licen|reuse with attribution")


VERIFY_NOTE = re.compile(r"(?i)^\s*(not yet verified|verified by|verified \d|unverified)")


def clean_eligibility(text):
    """drop directory bookkeeping (e.g. 'Verified by X; verified 2022-07-01') that is not about who can use a service."""
    if not text:
        return text
    parts = [p.strip() for p in re.split(r";\s*", text) if p.strip() and not VERIFY_NOTE.match(p)]
    return "; ".join(parts) or None


def now_toronto():
    try:
        from zoneinfo import ZoneInfo
        return __import__("datetime").datetime.now(ZoneInfo("America/Toronto"))
    except Exception:  # no time zone data on this machine: the server runs in Toronto anyway
        return __import__("datetime").datetime.now()


def open_now(hours, now):
    sched = parse_hours(hours)
    if sched["kind"] not in ("weekly", "always"):
        return False
    t = now.strftime("%H:%M")
    today, yesterday = DAYS[now.weekday()], DAYS[(now.weekday() - 1) % 7]
    if any(a <= t < b for a, b in sched["week"].get(today, [])):
        return True
    return any(b > "24:00" or (a > b) and t < b for a, b in sched["week"].get(yesterday, []))


GTA = ("mississauga", "brampton", "caledon", "markham", "vaughan", "richmond hill", "thornhill", "woodbridge", "concord",
       "maple", "king city", "aurora", "newmarket", "stouffville", "whitchurch-stouffville", "east gwillimbury", "georgina",
       "pickering", "ajax", "whitby", "oshawa", "clarington", "uxbridge", "oakville", "burlington", "milton", "halton hills")


def domain(url):
    try:
        return urllib.parse.urlparse(url if "//" in url else "https://" + url).netloc.lower().removeprefix("www.")
    except Exception:
        return ""


def group_locations(rows):
    """one card per place: programs an organization runs at the same address are listed together."""
    groups, order = {}, []
    for r in rows:
        sk = street_key(r.get("address")) or (r.get("address") or "").lower().strip() or f"id{r['service_id']}"
        first = re.findall(r"[a-z0-9]+", (r.get("name") or "").lower())
        org = (first[0][:4] if first else "") or domain(r.get("website") or "")
        k = f"{sk}|{org}"
        if k not in groups:
            groups[k] = r
            r["programs"] = []
            order.append(k)
        else:
            g = groups[k]
            label = r["name"] if r["name"] != g["name"] else r.get("program")
            if label and label not in g["programs"] and label != g["name"]:
                g["programs"].append(label)
            for f in ("hours", "phone", "website", "eligibility", "application"):
                if not g.get(f) and r.get(f):
                    g[f] = r[f]
                    if f == "hours":
                        g["hours_source"] = r.get("hours_source")
    return [groups[k] for k in order]


REC_LABEL = {"crc": ("Community recreation centre", None), "school": ("School (City recreation programs are held here)", "education_training"),
             "church": ("Church hall (City recreation programs are held here)", None), "camp": ("City camp site", None),
             "other": ("City recreation facility", None)}
SHELTER_WHO = {"Mixed Adult": "adults of any gender", "Men": "men", "Women": "women", "Youth": "youth (16 to 24)",
               "Families": "families with children"}


def tidy_labels(r):
    """plain words for the codes some sources use (works on older builds of the database too)."""
    m = re.fullmatch(r"(.+?) - (.+?) at (.+?) - (.+)", r.get("name") or "")
    if m and r["source_id"] == "on_cymh":  # "Agency - Service at Agency - Location" -> "Agency (Location)" + service
        r["name"], r["program"] = f"{m.group(1).strip()} ({m.group(4).strip()})", m.group(2).strip()
    if r["source_id"] == "tor_rec_locations":
        label, need = REC_LABEL.get(str(r.get("program") or "").strip().lower(), ("City recreation facility", None))
        r["program"] = label
        if need:
            r["need"] = need
    m = re.fullmatch(r"(Mixed Adult|Men|Women|Youth|Families) - (Emergency|Transitional)", r.get("eligibility") or "")
    if m:
        kind = "Emergency shelter" if m.group(2) == "Emergency" else "Transitional housing program"
        r["eligibility"] = f"{kind} for {SHELTER_WHO[m.group(1)]}"
    if r["source_id"] == "tor_shelter_occupancy" and not r.get("phone"):
        r["phone"] = "416-338-4766"
        r["application"] = r.get("application") or ("Beds in the City of Toronto shelter system are given out by Central Intake, "
                                                     "open 24 hours a day: call 416-338-4766.")
    elig = r.get("eligibility") or ""
    if elig.startswith("Programs: "):
        parts = [re.sub(r"\(.*?\)", "", x).strip().lower() for x in elig[10:].split(",")]
        r["eligibility"] = "Offers " + ", ".join(x for x in parts if x) + " care"


def api_services(q):
    area = "(is_toronto=1 or lower(trim(city)) in (%s))" % ",".join("?" * len(GTA)) if q.get("area") == "gta" else "is_toronto=1"
    where, args = [area, "coalesce(is_duplicate,0)=0",
                   "not (source_id='edu_odef' and program like 'School (%')",
                   "not (source_id='tor_rec_locations' and lower(coalesce(program,'')) in ('park','garden','stadium','outdoor ice rink'))"], list(GTA) if q.get("area") == "gta" else []
    # (elementary and secondary schools are in the data but are not services people look up for help)
    need = q.get("need")
    if need:
        where.append("((case when source_id='tor_rec_locations' and lower(coalesce(program,''))='school' then 'education_training' "
                     "else need end)=? or also_needs like ?)")
        args += [need, f"%{need},%"]
    for tok in re.findall(r"\w{2,}", (q.get("q") or "").lower())[:6]:
        where.append("lower(coalesce(name,'')||' '||coalesce(program,'')||' '||coalesce(eligibility,'')||' '||coalesce(address,'')) like ?")
        args.append(f"%{tok}%")
    if q.get("hours") == "1":
        where.append("hours is not null and hours!=''")
    if q.get("current") == "1":
        where.append("coalesce(record_current,1)=1")
    sql = f"select {service_cols()} from services where {' and '.join(where)}"
    rows = [dict(r) for r in db().execute(sql, args)]
    if q.get("open") == "1":
        now = now_toronto()
        rows = [r for r in rows if open_now(r["hours"], now)]
    origin = locate(q)
    if origin and q.get("within"):
        lim = float(q["within"])
        rows = [r for r in rows if r["latitude"] and km(origin, (r["latitude"], r["longitude"])) <= lim]
    if origin and q.get("sort") != "best":
        for r in rows:
            r["km"] = round(km(origin, (r["latitude"], r["longitude"])), 2) if r["latitude"] else None
        rows.sort(key=lambda r: (r["km"] is None, round(r["km"] or 0, 1), r["record_current"] == 0))
    else:
        words = re.findall(r"\w{2,}", (q.get("q") or "").lower())[:6]

        def relevance(r):  # whole-word hits in the name count most, then the program, then anywhere
            name, prog = (r["name"] or "").lower(), (r["program"] or "").lower()
            return -sum(3 * bool(re.search(r"\b" + re.escape(w) + r"\b", name)) +
                        bool(re.search(r"\b" + re.escape(w) + r"\b", prog)) for w in words)

        rows.sort(key=lambda r: (relevance(r), r["record_current"] == 0, -(r["has_availability"] or 0),
                                 -(1 if r["hours"] else 0), r["name"] or ""))
    if q.get("sort") == "az":
        rows.sort(key=lambda r: (r["name"] or "").lower())
    if origin:
        for r in rows:
            r.setdefault("km", round(km(origin, (r["latitude"], r["longitude"])), 2) if r["latitude"] else None)
    rows = group_locations(rows)
    meta = source_meta()
    page = int(q.get("offset") or 0)
    out = rows[page:page + 40]
    for r in out:
        r["eligibility"] = clean_eligibility(r.get("eligibility"))
        tidy_labels(r)
        r["schedule"] = parse_hours(r["hours"])
        r["website"] = fix_link(r["website"])
        m = meta.get(r["source_id"], {})
        r["source_name"], r["source_url"] = source_label(r["source_id"], m), m.get("landing_url")
        r["open_licence"] = bool(OPEN_LICENCE.search(m.get("licence") or ""))
    asked = bool(q.get("near") or q.get("lat"))
    return {"total": len(rows), "origin": origin, "near_found": bool(origin) if asked else None, "items": out}


def api_needs(_q):
    return [dict(r) for r in db().execute(
        "select need, label, status, current_toronto, with_hours, with_live_availability, current_opportunities from need_coverage")]


SHOWABLE = "1=1"  # every collected posting is shown (freehire included since 2026-12-06)


def api_opportunities(q):
    where, args = ["is_toronto=1", SHOWABLE], []
    if q.get("type") == "jobs":
        where.append("kind like 'job posting%'")
    elif q.get("type") == "programs":
        where.append("kind not like 'job posting%'")
    if q.get("kind"):
        where.append("kind like ?")
        args.append(q["kind"] + "%")
    for tok in re.findall(r"\w{2,}", (q.get("q") or "").lower())[:6]:
        where.append("lower(coalesce(title,'')||' '||coalesce(category,'')||' '||coalesce(detail,'')||' '||coalesce(location,'')) like ?")
        args.append(f"%{tok}%")
    # past one-off sessions are dropped; repeating sessions collapse to one row with the next date and a count
    where.append("(kind like 'job posting%' or date is null or date not like '20%' or substr(date,1,10) >= date('now'))")
    w = " and ".join(where)
    grouped = (f"select kind, title, category, location, detail, url, source_id, "
               f"case when kind like 'job posting%' then max(date) else min(date) end date, count(*) sessions "
               f"from opportunities where {w} group by kind, title, location")
    total = db().execute(f"select count(*) from ({grouped})", args).fetchone()[0]
    off = int(q.get("offset") or 0)
    items = [dict(r) for r in db().execute(
        f"select * from ({grouped}) order by case when kind like 'job posting%' then 0 else 1 end, "
        f"case when kind like 'job posting%' then -julianday(substr(date,1,10)) else julianday(substr(date,1,10)) end "
        f"limit 40 offset ?", args + [off])]
    for r in items:
        r["url"] = fix_link(r["url"])
    kinds = [dict(r) for r in db().execute(
        "select case when kind like 'job posting%' then 'job posting' else kind end k, count(*) n from opportunities "
        f"where is_toronto=1 and {SHOWABLE} and kind not like 'job posting%' group by 1 order by 2 desc")]
    return {"total": total, "items": items, "kinds": kinds}


def api_stats(_q):
    c = db()
    one = lambda sql: c.execute(sql).fetchone()[0]
    s = {}
    s["meta"] = dict(c.execute("select key, value from meta").fetchall())
    s["totals"] = {
        "sources": one("select count(*) from sources where status='loaded'"),
        "rows": one("select coalesce(sum(row_count),0) from sources where status='loaded'"),
        "services": one("select count(*) from services where is_toronto=1 and coalesce(is_duplicate,0)=0"),
        "hours": one("select count(*) from services where is_toronto=1 and coalesce(is_duplicate,0)=0 and hours is not null and hours!=''"),
        "geo": one("select count(*) from services where is_toronto=1 and coalesce(is_duplicate,0)=0 and latitude is not null"),
        "dupes": one("select count(*) from services where is_toronto=1 and is_duplicate=1"),
        "archived": one("select count(*) from services_archived where is_toronto=1") if has("services_archived") else 0,
        "jobs": one("select count(*) from opportunities where is_toronto=1 and kind like 'job posting%'"),
        "jobs_showable": one(f"select count(*) from opportunities where is_toronto=1 and kind like 'job posting%' and {SHOWABLE}"),
        "programs": one("select count(*) from opportunities where is_toronto=1 and kind not like 'job posting%'"),
    }
    s["coverage"] = api_needs(None)
    s["sources"] = [dict(r) for r in c.execute(
        "select f.source_id, f.name, f.category, f.rows, f.newest, f.freshness, p.derived_211, s.licence "
        "from source_freshness f left join provenance p using(source_id) left join sources s using(source_id) order by f.newest desc")]
    s["freshness"] = [dict(r) for r in c.execute("select freshness, count(*) n, sum(rows) r from source_freshness group by 1")]
    s["jobs_by_source"] = [dict(r) for r in c.execute(
        "select kind, count(*) n from opportunities where is_toronto=1 and kind like 'job posting%' group by 1 order by 2 desc")]
    s["programs_by_kind"] = [dict(r) for r in c.execute(
        "select kind, count(*) n from opportunities where is_toronto=1 and kind not like 'job posting%' group by 1 order by 2 desc")]
    s["web_health"] = [dict(r) for r in c.execute("select status, count(*) n from link_status group by 1 order by 2 desc")] if has("link_status") else []
    if has("raw_fed_jobbank"):
        s["jobbank_months"] = [dict(r) for r in c.execute(
            "select month, count(*) n, sum(case when economic_region like 'Toronto%' then 1 else 0 end) toronto "
            "from raw_fed_jobbank group by month order by min(first_posting_date)")]
    s["shelter"] = [dict(r) for r in c.execute(
        "select occupancy_date d, round(100.0*sum(cast(occupied_beds as real))/nullif(sum(cast(capacity_actual_bed as real)),0),1) beds, "
        "round(100.0*sum(cast(occupied_rooms as real))/nullif(sum(cast(capacity_actual_room as real)),0),1) rooms "
        "from raw_tor_shelter_occupancy where occupancy_date >= date((select max(occupancy_date) from raw_tor_shelter_occupancy), '-120 day') "
        "group by 1 order by 1")] if has("raw_tor_shelter_occupancy") else []
    if has("raw_adzuna_market"):
        m = lambda measure, order="key": [dict(r) for r in c.execute(
            f"select key, value from raw_adzuna_market where measure=? order by {order}", (measure,))]
        s["market"] = {"salary_by_month": m("average_salary_by_month"),
                       "top_companies": m("vacancies_by_company", "value desc"),
                       "regions": m("vacancies_by_region", "value desc")[:10]}
    return s


JOB_FILTERS = {"province": "province", "mode": "mode", "type": "type", "source": "source"}


def api_jobs(q):
    """jobs with filters; each facet's counts apply every other filter, so the numbers match what you'd get."""
    if not has("jobs"):
        return {"total": 0, "items": [], "facets": {}}
    conds = {}
    if q.get("city"):
        conds["city"] = ("lower(city)=?", [q["city"].strip().lower()])
    for key, col in JOB_FILTERS.items():
        vals = [v for v in (q.get(key) or "").split("|") if v]
        if vals:
            conds[key] = (f"{col} in ({','.join('?' * len(vals))})", vals)
    if q.get("days"):
        conds["days"] = ("posted >= date('now', ?)", [f"-{int(q['days'])} day"])
    words = re.findall(r"\w{2,}", (q.get("q") or "").lower())[:6]
    text = [("lower(title||' '||coalesce(employer,'')||' '||coalesce(category,'')) like ?", [f"%{w}%"]) for w in words]

    def where(skip=None):
        parts = [c for k, c in conds.items() if k != skip] + text
        sql = " and ".join(p for p, _ in parts) or "1=1"
        return sql, [a for _, args in parts for a in args]

    w, args = where()
    total = db().execute(f"select count(*) from jobs where {w}", args).fetchone()[0]
    off = int(q.get("offset") or 0)
    items = [dict(r) for r in db().execute(
        f"select title, employer, city, province, province_name, mode, type, salary, posted, category, source, url, url_kind "
        f"from jobs where {w} order by case when city='Toronto' then 0 when province='ON' then 1 when mode='Remote' then 2 else 3 end, "
        f"(posted is null or posted=''), posted desc limit 30 offset ?", args + [off])]
    facets = {}
    for key, col in list(JOB_FILTERS.items()) + [("city", "city")]:
        fw, fargs = where(key)
        lim = "limit 40" if key == "city" else ""
        facets[key] = [dict(v=r[0], n=r[1]) for r in db().execute(
            f"select {col}, count(*) from jobs where {fw} and {col} is not null and {col}!='' group by 1 order by 2 desc {lim}", fargs)]
    return {"total": total, "items": items, "facets": facets}


def enrich(r):
    """the same clean-up the search results get"""
    meta = source_meta().get(r["source_id"], {})
    r["eligibility"] = clean_eligibility(r.get("eligibility"))
    tidy_labels(r)
    r["schedule"] = parse_hours(r["hours"])
    r["website"] = fix_link(r["website"])
    r["source_name"], r["source_url"] = source_label(r["source_id"], meta), meta.get("landing_url")
    return r


def api_service(q):
    """one service, with the other programs at the same place, the same organization elsewhere, and similar help nearby"""
    sid = int(q.get("id") or 0)
    row = db().execute(f"select {service_cols()}, street_key from services where service_id=?", (sid,)).fetchone()
    if not row:
        return {"error": "not found"}
    r = enrich(dict(row))
    first = (re.findall(r"[a-z0-9]+", (r["name"] or "").lower()) or [""])[0][:4]
    here, elsewhere, related = [], [], []
    if r.get("street_key"):
        for x in db().execute(f"select {service_cols()} from services where street_key=? and service_id!=? and coalesce(is_duplicate,0)=0", (r["street_key"], sid)):
            x = dict(x)
            if (re.findall(r"[a-z0-9]+", (x["name"] or "").lower()) or [""])[0][:4] == first:
                here.append(enrich(x))
    dom = domain(r["website"] or "")
    if dom and dom not in ("toronto.ca", "ontario.ca", "canada.ca", "google.com", "facebook.com", "navigi.ca"):
        for x in db().execute(f"select {service_cols()}, street_key from services where website like ? and service_id!=? "
                              f"and coalesce(is_duplicate,0)=0 and (is_toronto=1 or lower(trim(city)) in ({','.join('?' * len(GTA))})) limit 60",
                              (f"%{dom}%", sid, *GTA)):
            x = dict(x)
            if x.get("street_key") != r.get("street_key") and x["street_key"]:
                elsewhere.append(enrich(x))
    seen = set()
    elsewhere = [e for e in elsewhere if not (e["street_key"] in seen or seen.add(e["street_key"]))][:12]
    if r["latitude"]:
        for x in db().execute(f"select {service_cols()} from services where need=? and service_id!=? and coalesce(is_duplicate,0)=0 "
                              f"and latitude between ? and ? and longitude between ? and ? and coalesce(record_current,1)=1 limit 300",
                              (r["need"], sid, r["latitude"] - .05, r["latitude"] + .05, r["longitude"] - .07, r["longitude"] + .07)):
            x = dict(x)
            x["km"] = round(km((r["latitude"], r["longitude"]), (x["latitude"], x["longitude"])), 1)
            if x["km"] > 0.05:
                related.append(x)
        related = [enrich(x) for x in sorted(related, key=lambda x: x["km"])[:4]]
    return {"service": r, "here": here, "elsewhere": elsewhere, "related": related}


SUGGEST_FILE = HERE.parent / "data" / "suggestions.jsonl"


def save_suggestion(body):
    """'Suggest an update' notes go to a local file for a person to review; nothing is changed automatically."""
    import datetime as _dt
    rec = {"at": _dt.datetime.now().isoformat(timespec="seconds"), "service_id": body.get("service_id"),
           "name": str(body.get("name") or "")[:200], "what": str(body.get("what") or "")[:80],
           "details": str(body.get("details") or "")[:2000], "contact": str(body.get("contact") or "")[:200]}
    with open(SUGGEST_FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec) + chr(10))
    return {"ok": True}


ROUTES = {"/api/service": api_service, "/api/jobs": api_jobs, "/api/services": api_services, "/api/needs": api_needs, "/api/opportunities": api_opportunities, "/api/stats": api_stats}
STATIC = {"/": "index.html", "/index.html": "index.html"}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if urllib.parse.urlparse(self.path).path != "/api/suggest":
            return self.send(404, b"not found", "text/plain")
        try:
            n = min(int(self.headers.get("Content-Length") or 0), 20000)
            self.send(200, json.dumps(save_suggestion(json.loads(self.rfile.read(n) or b"{}"))).encode(), "application/json")
        except Exception as e:  # noqa: BLE001
            self.send(400, json.dumps({"error": type(e).__name__}).encode(), "application/json")

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        if u.path in ROUTES:
            try:
                self.send(200, json.dumps(ROUTES[u.path](q), default=str).encode(), "application/json")
            except Exception as e:  # noqa: BLE001
                self.send(500, json.dumps({"error": f"{type(e).__name__}: {e}"}).encode(), "application/json")
        elif u.path in STATIC:
            self.send(200, (HERE / STATIC[u.path]).read_bytes(), "text/html; charset=utf-8")
        else:
            self.send(404, b"not found", "text/plain")


if __name__ == "__main__":
    print(f"City Resources portal on http://127.0.0.1:{PORT}  (data: {DB})")
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
