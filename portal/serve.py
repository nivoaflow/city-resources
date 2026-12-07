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

HERE = Path(__file__).resolve().parent
DB = HERE.parent / "data" / "city_resources.db"
PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
SERVICE_COLS = ("service_id, name, program, need, also_needs, address, city, postal_code, latitude, longitude, phone, "
                "website, hours, hours_source, eligibility, application, source_id, last_updated, record_current, "
                "website_status, has_availability, available_units")
_local = threading.local()
_addr_index = None
_addr_lock = threading.Lock()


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
    """first three postal characters -> average position of services there (good enough to sort by distance)."""
    global _fsa
    if _fsa is None:
        _fsa = {r[0]: (r[1], r[2]) for r in db().execute(
            "select upper(substr(replace(postal_code,' ',''),1,3)), avg(latitude), avg(longitude) from services "
            "where postal_code is not null and latitude is not null and is_toronto=1 group by 1 having count(*)>=3")}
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
            "select s.source_id, s.name, s.licence, s.landing_url, p.origin, p.derived_211, f.freshness "
            "from sources s left join provenance p using(source_id) left join source_freshness f using(source_id)")}
        _local.meta = meta
    return _local.meta


OPEN_LICENCE = re.compile(r"(?i)open[- ](government|data)|open licen|reuse with attribution")


VERIFY_NOTE = re.compile(r"(?i)^\s*(not yet verified|verified by|verified \d|unverified)")


def clean_eligibility(text):
    """drop directory bookkeeping (e.g. 'Verified by X; verified 2022-07-01') that is not about who can use a service."""
    if not text:
        return text
    parts = [p.strip() for p in re.split(r";\s*", text) if p.strip() and not VERIFY_NOTE.match(p)]
    return "; ".join(parts) or None


def api_services(q):
    where, args = ["is_toronto=1", "coalesce(is_duplicate,0)=0"], []
    need = q.get("need")
    if need:
        where.append("(need=? or also_needs like ?)")
        args += [need, f"%{need},%"]
    for tok in re.findall(r"\w{2,}", (q.get("q") or "").lower())[:6]:
        where.append("lower(coalesce(name,'')||' '||coalesce(program,'')||' '||coalesce(eligibility,'')||' '||coalesce(address,'')) like ?")
        args.append(f"%{tok}%")
    if q.get("hours") == "1":
        where.append("hours is not null and hours!=''")
    if q.get("current") == "1":
        where.append("coalesce(record_current,1)=1")
    sql = f"select {SERVICE_COLS} from services where {' and '.join(where)}"
    rows = [dict(r) for r in db().execute(sql, args)]
    origin = locate(q)
    if origin:
        for r in rows:
            r["km"] = round(km(origin, (r["latitude"], r["longitude"])), 2) if r["latitude"] else None
        rows.sort(key=lambda r: (r["km"] is None, r["km"] or 0))
    else:
        rows.sort(key=lambda r: (-(r["has_availability"] or 0), -(1 if r["hours"] else 0), -(r["record_current"] if r["record_current"] is not None else 1), r["name"] or ""))
    meta = source_meta()
    page = int(q.get("offset") or 0)
    out = rows[page:page + 40]
    for r in out:
        r["eligibility"] = clean_eligibility(r.get("eligibility"))
        m = meta.get(r["source_id"], {})
        r["source_name"], r["source_url"] = m.get("name"), m.get("landing_url")
        r["open_licence"] = bool(OPEN_LICENCE.search(m.get("licence") or ""))
    asked = bool(q.get("near") or q.get("lat"))
    return {"total": len(rows), "origin": origin, "near_found": bool(origin) if asked else None, "items": out}


def api_needs(_q):
    return [dict(r) for r in db().execute(
        "select need, label, status, current_toronto, with_hours, with_live_availability, current_opportunities from need_coverage")]


SHOWABLE = "kind not like '%research only%'"  # freehire postings are research-only under its keyless terms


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
    return s


ROUTES = {"/api/services": api_services, "/api/needs": api_needs, "/api/opportunities": api_opportunities, "/api/stats": api_stats}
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
