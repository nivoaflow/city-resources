"""Local portal for counsellors: search Toronto services, jobs and programs, and see data stats.

Reads data/city_resources.db (read-only). No dependencies beyond the Python standard library.
Run:  python -I portal/serve.py   then open http://127.0.0.1:8765
"""
from __future__ import annotations

import json
import math
import os
import re
import sqlite3
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # -I leaves the script folder off the path
sys.path.insert(1, str(Path(__file__).resolve().parent.parent))  # submissions.py
from hours import DAYS, parse_hours  # noqa: E402
import topics as T  # noqa: E402
import er_live  # noqa: E402

HERE = Path(__file__).resolve().parent
DB = Path(sys.argv[2]) if len(sys.argv) > 2 else HERE.parent / "data" / "city_resources.db"  # optional: another copy of the database
PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
HOST = os.environ.get("PORTAL_HOST", "127.0.0.1")  # 0.0.0.0 inside a container
# behind a reverse proxy (Traefik), the visitor's address is the first one in X-Forwarded-For
TRUST_PROXY = os.environ.get("PORTAL_TRUST_PROXY") == "1"
SERVICE_COLS = ("service_id, name, program, need, also_needs, address, city, postal_code, latitude, longitude, phone, "
                "website, email, contact_source, description, languages, cost, tags, hours, hours_source, eligibility, application, source_id, last_updated, record_current, "
                "website_status, has_availability, available_units, location_id, merged_sources, street_key, is_toronto, "
                "description_source, application_source, neighbourhood, ward, near_station, near_stop, "
                "charity_bn, charity_name, charity_category, charity_programs, charity_year, forms, conflicts, history_key, "
                "site_checked, site_note, hours_updated")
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


SOURCE_LABEL = {"submitted": "the organization itself (sent through this site and checked by a person)",
    "navigi_on": "Navigi, a community services directory", "emp_eoworks": "Employment Ontario (WCG Services)",
    "mh_raam": "META:PHI addiction medicine clinics", "tor_libraries": "Toronto Public Library",
    "on_cymh": "the Government of Ontario's mental health services list", "on_child_care": "the Government of Ontario's licensed child care list",
    "edu_odef": "Statistics Canada", "health_odhf": "Statistics Canada", "org_ymca": "the YMCA of Greater Toronto website",
    "food_dailybread": "Daily Bread Food Bank", "food_feedontario": "Feed Ontario", "food_nyh_agencies": "North York Harvest Food Bank",
    "legal_cleo_toronto": "CLEO (Community Legal Education Ontario)", "legal_cleo_specialty": "CLEO (Community Legal Education Ontario)",
    "gov_service_canada": "Service Canada", "gov_serviceontario": "ServiceOntario", "mh_ywho": "Youth Wellness Hubs Ontario",
    "ind_tassc": "TASSC (Toronto Aboriginal Support Services Council)", "opp_triec": "TRIEC Mentoring Partnership",
    "mh_scs": "Health Canada", "dis_sa_offices": "the Government of Ontario",
    "curated_own_site": "the organization's own website, checked by hand",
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


STALE_YEARS = 2  # hours a source published longer ago than this are shown, but not trusted for "open now"


def hours_schedule(r):
    """the parsed hours, marked 'stale' (with the year) when they come from an old list rather than a recent
    source, the organization's website or OpenStreetMap"""
    sched = parse_hours(r.get("hours"))
    m = re.search(r"(?:19|20)\d\d", str(r.get("hours_updated") or r.get("last_updated") or ""))  # '2020-12-15' or '23/04/2018'
    year = m.group() if m else ""
    if sched["kind"] in ("weekly", "always", "monthly") and (r.get("hours_source") or "source") == "source" and year             and int(year) <= now_toronto().year - STALE_YEARS:
        sched = dict(sched, kind="stale", shape=sched["kind"], year=int(year))
    return sched


def open_now(hours, now, row=None):
    if row is not None and hours_schedule(row)["kind"] == "stale":
        return False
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


def fold(s):
    """for matching names however they are typed: 'St. Stephen's & Co' ~ 'saint stephens and co'"""
    import unicodedata
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode().lower()
    s = s.replace("&", " and ").replace("'", "")
    s = re.sub(r"[^a-z0-9|]+", " ", s)
    s = re.sub(r"\bsaint\b", "st", s)
    return " " + re.sub(r"\s+", " ", s).strip() + " "


def name_tests(text):
    """every typed word must start a word of the name: 'ymca nor' finds 'YMCA North York'"""
    words = fold(text).split()
    return [re.compile(r"[ |]" + re.escape(w)) for w in words[:8] if w != "|"]


def api_names(q):
    """places whose name (or their programs' names) match what is typed, for the name box"""
    idx = listings()
    tests = name_tests(q.get("q") or "")
    if not tests or len((q.get("q") or "").strip()) < 2:
        return {"items": []}
    whole = fold(q.get("q"))
    best = {}
    for r in idx["rows"]:
        if not all(t.search(r["_name"]) for t in tests):
            continue
        name_only = r["_name"].split("|")[0]
        score = (0 if name_only.startswith(whole.rstrip()) else 1 if all(t.search(name_only) for t in tests) else 2,
                 0 if r["_tor"] else 1)
        loc = r["location_id"]
        if loc not in best or score < best[loc][0]:
            best[loc] = (score, r)
    ranked = sorted(best.items(), key=lambda kv: (kv[1][0], (idx["main"][kv[0]]["name"] or "").lower()))
    items = []
    for loc, (score, r) in ranked[:8]:
        m = idx["main"][loc]
        items.append({"service_id": m["service_id"], "name": m["name"], "address": m.get("address"), "city": m.get("city"),
                      "via": r["name"] if r is not m and r["name"] != m["name"] else None,
                      "programs": len(idx["by_loc"][loc])})
    return {"items": items, "total": len(best)}


_index = {"key": None}
_index_lock = threading.Lock()
EXCLUDE_REC = ("park", "garden", "stadium", "outdoor ice rink")


def prog_label(r, main):
    """the program's own name, without the organization in front: 'ACCESS Scarborough - Bridging Program' -> 'Bridging Program'"""
    name = (r.get("name") or "").strip()
    if name == (main.get("name") or "").strip():
        return (r.get("program") or name).strip()
    parts = [x.strip() for x in name.split(" - ") if x.strip()]
    return parts[-1] if len(parts) > 1 else name


def listings():
    """every listing shown on the site, held in memory and rebuilt when the database is rebuilt.
    Search and the home page counts work on this, so a place with many programs counts once."""
    key = db().execute("select value from meta where key='built_at'").fetchone() if has("meta") else None
    key = key[0] if key else None
    with _index_lock:
        if _index["key"] == key and _index.get("rows") is not None:
            return _index
        rows = []
        gta = ",".join("?" * len(GTA))
        for r in db().execute(f"select {service_cols()} from services where coalesce(is_duplicate,0)=0 and "
                              f"(is_toronto=1 or lower(trim(city)) in ({gta}))", GTA):
            r = dict(r)
            prog = str(r.get("program") or "").strip().lower()
            if r["source_id"] == "edu_odef" and prog.startswith("school ("):
                continue  # elementary and secondary schools: in the data, but not services people look up
            if r["source_id"] == "tor_rec_locations" and prog in EXCLUDE_REC:
                continue
            tidy_labels(r)
            if r.get("location_id") is None:
                r["location_id"] = r["service_id"]
            r["_needs"] = {r["need"]} | {x for x in str(r.get("also_needs") or "").split(",") if x}
            # Navigi's topic tags are its broad categories ("Education and training"), not what the place offers: leave them out
            keys = ("name", "program", "eligibility", "description") + (() if r["source_id"] == "navigi_on" else ("tags",))
            # a description read from the agency's website describes the whole agency: it shows on the page, but
            # topic matching uses only what the sources say, so one broad "About us" does not put a place in every topic
            if str(r.get("description_source") or "").startswith("agency website"):
                keys = tuple(k for k in keys if k != "description")
            r["_text"] = " ".join(str(r.get(k) or "") for k in keys).lower()
            r["_who"] = " ".join(str(r.get(k) or "") for k in ("name", "program", "eligibility")).lower()
            r["_where"] = " ".join(str(r.get(k) or "") for k in ("address", "city", "neighbourhood", "ward")).lower()
            # unconfirmed for years and no phone or website to check it: found by name only
            r["_hidden"] = r.get("record_current") == 0 and not r.get("phone") and not r.get("website")
            r["_name"] = fold(str(r.get("name") or "") + " | " + str(r.get("program") or ""))
            r["_tor"] = int(r.get("is_toronto") or 0) == 1
            rows.append(r)
        by_loc = {}
        for r in rows:
            by_loc.setdefault(r["location_id"], []).append(r)
        main = {}
        for loc, rs in by_loc.items():
            main[loc] = next((r for r in rs if r["service_id"] == loc), rs[0])
        _index.update(key=key, rows=rows, by_loc=by_loc, main=main, topics=None)
        return _index


def topic_filter(q):
    """the row tests asked for: type of help, a situation or kind of help, a group of people, words"""
    tests, label = [], None
    if q.get("need"):
        n = q["need"]
        tests.append(lambda r, n=n: n in r["_needs"])
    if q.get("topic"):
        t = T.find(q["topic"])
        if t:
            label = t[0]
            tests.append(T.matcher(t[1], t[2]))
    if q.get("sit"):
        ms = [T.matcher(*T.find(x)[1:3]) for x in q["sit"].split(",") if T.find(x)]
        if ms:
            tests.append(lambda r, ms=ms: any(m(r) for m in ms))
    if q.get("who"):
        for pid in q["who"].split(","):
            m = T.people_matcher(pid)
            if m:
                tests.append(m)
    if q.get("name"):
        nt = name_tests(q["name"])
        tests.append(lambda r, nt=nt: all(t.search(r["_name"]) for t in nt))
        label = f"Places named “{q['name'].strip()}”"
    for tok in re.findall(r"\w{2,}", (q.get("q") or "").lower())[:6]:  # from the start of a word: "food" finds "foodbank", not "seafood"
        w = re.compile(r"\b" + re.escape(tok))
        tests.append(lambda r, w=w: bool(w.search(r["_text"]) or w.search(r["_where"])))
    return tests, label


def api_services(q):
    idx = listings()
    gta = q.get("area") == "gta"
    tests, label = topic_filter(q)
    base = [r for r in idx["rows"] if (gta or r["_tor"] or q.get("name")) and (q.get("name") or not r["_hidden"])]
    rows = [r for r in base if all(t(r) for t in tests)]
    if q.get("hours") == "1":
        rows = [r for r in rows if r.get("hours")]
    if q.get("open") == "1":
        now = now_toronto()
        rows = [r for r in rows if open_now(r["hours"], now, r)]
    if q.get("free") == "1":
        rows = [r for r in rows if re.search(r"(?i)\bfree\b|no cost|no fee", " ".join(str(r.get(k) or "") for k in ("cost", "program", "eligibility")))]
    origin = locate(q)
    dist = {}
    if origin:
        for r in rows:
            if r["latitude"]:
                dist[r["service_id"]] = round(km(origin, (r["latitude"], r["longitude"])), 2)
        if q.get("within"):
            lim = float(q["within"])
            rows = [r for r in rows if dist.get(r["service_id"], 1e9) <= lim]
    words = re.findall(r"\w{2,}", (q.get("q") or "").lower())[:6]

    def relevance(r):  # typed words in the name count most, then in the program
        name, prog = (r["name"] or "").lower(), (r["program"] or "").lower()
        return -sum(3 * bool(re.search(r"\b" + re.escape(w), name)) + 2 * bool(re.search(r"\b" + re.escape(w) + r"\b", name))
                    + bool(re.search(r"\b" + re.escape(w), prog)) for w in words)
    if origin and q.get("sort") not in ("best", "az"):  # closest first; with typed words, places named for them come first
        rows.sort(key=lambda r: (relevance(r) if words else 0, r["service_id"] not in dist,
                                 round(dist.get(r["service_id"], 0), 1), r["record_current"] == 0))
    elif q.get("name") and not origin and q.get("sort") != "az":  # Toronto first, then places whose own name matches
        nt = name_tests(q["name"])
        rows.sort(key=lambda r: (not r["_tor"], not all(t.search(r["_name"].split("|")[0]) for t in nt),
                                 (idx["main"][r["location_id"]]["name"] or "").lower()))
    elif q.get("sort") == "az":
        rows.sort(key=lambda r: (idx["main"][r["location_id"]]["name"] or "").lower())
    else:  # places that are mainly about what was asked first (an employment centre before a shelter with a job program)
        housing = (q.get("topic") or "").startswith("housing") or q.get("need") == "housing_shelter"
        main_hit = {}

        found = T.find(q.get("topic")) if q.get("topic") else None
        tneeds = list(found[1] or []) if found else ([q["need"]] if q.get("need") else [])
        tw = (found[2] or "") if found and "." in q.get("topic", "") else ""
        name_rx = re.compile(tw.removeprefix("@who:").split(" @not:")[0], re.I) if tw else None

        def about(r):  # 0: the place's own listing is the topic's main kind of help; 1: another of its kinds; 2: other
            loc = r["location_id"]
            if loc not in main_hit:
                m = idx["main"][loc]
                own = all(t(m) for t in tests)  # the place itself, not just one of its programs, is what was asked
                named = bool(name_rx and name_rx.search(str(m.get("name") or "")))  # "Youth Centre" for youth programs
                main_hit[loc] = (0 if own and named else 1 if own and tneeds and m["need"] == tneeds[0] else 2 if own else
                                 3 if m["need"] in tneeds else 4)
            return main_hit[loc]
        rows.sort(key=lambda r: (relevance(r), r["record_current"] == 0, about(r),
                                 -(r["has_availability"] or 0) if housing else 0,
                                 -(1 if r["hours"] else 0), -len(idx["by_loc"][r["location_id"]]), r["name"] or ""))
    # one card per place: the organization's main listing, with the programs that matched and the rest
    order, matched = [], {}
    for r in rows:
        loc = r["location_id"]
        if loc not in matched:
            matched[loc] = []
            order.append(loc)
        matched[loc].append(r)
    off = int(q.get("offset") or 0)
    meta = source_meta()
    items = []
    for loc in order[off:off + 20]:
        m = idx["main"][loc]
        card = {k: v for k, v in m.items() if not k.startswith("_")}
        others = [x for x in idx["by_loc"][loc] if x is not m]
        hit = [prog_label(x, m) for x in matched[loc] if x is not m]
        card["programs"] = list(dict.fromkeys([prog_label(x, m) for x in others]))
        card["matched"] = list(dict.fromkeys(hit))
        if not card.get("hours"):  # the place lists no hours but one of its programs does
            h = next((x for x in others if x.get("hours")), None)
            if h:
                card["hours"], card["hours_source"] = h["hours"], h.get("hours_source")
        ds = [dist[x["service_id"]] for x in idx["by_loc"][loc] if x["service_id"] in dist]
        card["km"] = min(ds) if ds else None
        if m not in matched[loc]:  # label the card by what matched (a newcomer job program), not the place's main listing
            card["need"] = matched[loc][0]["need"]
        card["eligibility"] = clean_eligibility(card.get("eligibility"))
        card["schedule"] = hours_schedule(card)
        card["website"] = fix_link(card["website"])
        mm = meta.get(card["source_id"], {})
        card["source_name"] = source_label(card["source_id"], mm)
        items.append(card)
    # counts for the filter panel: each kind of help in this situation, and each group of people
    facets = {}
    sit = (q.get("topic") or q.get("sit") or "").split(".")[0].split(",")[0]
    rest = topic_filter({k: v for k, v in q.items() if k not in ("topic", "sit", "need")})[0]
    pool = [r for r in base if all(t(r) for t in rest)]
    for sid, _l, _d, needs, words, subs in T.SITUATIONS:
        if sid == sit:
            facets["topics"] = [{"id": f"{sid}.{x[0]}", "label": x[1],
                                 "n": len({r["location_id"] for r in pool if T.matcher(needs if x[3] is None else x[3], x[4])(r)})} for x in subs]
    asked = bool(q.get("near") or q.get("lat"))
    return {"total": len(order), "programs": len(rows), "origin": origin, "near_found": bool(origin) if asked else None,
            "label": label, "items": items, "facets": facets}


def api_topics(_q):
    """situations, kinds of help and groups of people, with how many places each has in Toronto"""
    idx = listings()
    if idx.get("topics"):
        return idx["topics"]
    rows = [r for r in idx["rows"] if r["_tor"] and not r["_hidden"]]
    places = lambda f: len({r["location_id"] for r in rows if f(r)})
    out = {"places": len({r["location_id"] for r in rows}), "listings": len(rows), "situations": [], "people": []}
    for sid, label, desc, needs, words, subs in T.SITUATIONS:
        out["situations"].append({"id": sid, "label": label, "desc": desc, "n": places(T.matcher(needs, words)),
                                  "subs": [{"id": f"{sid}.{x[0]}", "label": x[1], "desc": x[2],
                                            "n": places(T.matcher(needs if x[3] is None else x[3], x[4]))} for x in subs]})
    for pid, label, _n, _w in T.PEOPLE:
        out["people"].append({"id": pid, "label": label, "n": places(T.people_matcher(pid))})
    idx["topics"] = out
    return out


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
        if r["source_id"] == "services" and str(r.get("detail") or "").isdigit():
            r["service_id"] = int(r["detail"])
        r.pop("detail", None)
    kinds = [dict(r) for r in db().execute(
        "select case when kind like 'job posting%' then 'job posting' else kind end k, count(*) n from opportunities "
        f"where is_toronto=1 and {SHOWABLE} and kind not like 'job posting%' group by 1 order by 2 desc")]
    return {"total": total, "items": items, "kinds": kinds}


def api_stats(_q):
    c = db()
    one = lambda sql: c.execute(sql).fetchone()[0]
    s = {}
    s["meta"] = dict(c.execute("select key, value from meta").fetchall())
    shown = [r for r in listings()["rows"] if r["_tor"]]
    s["totals"] = {
        "sources": one("select count(*) from sources where status='loaded'"),
        "rows": one("select coalesce(sum(row_count),0) from sources where status='loaded'"),
        # counted from what the site shows (the search index), so About, Home and search agree
        "services": len(shown),
        "places": len({r["location_id"] for r in shown}),
        "hours": sum(1 for r in shown if r.get("hours")),
        "geo": sum(1 for r in shown if r.get("latitude")),
        "dupes": one("select count(*) from services where is_toronto=1 and is_duplicate=1"),
        "archived": one("select count(*) from services_archived where is_toronto=1") if has("services_archived") else 0,
        "jobs": one("select count(*) from opportunities where is_toronto=1 and kind like 'job posting%'"),
        "jobs_showable": one("select count(*) from jobs") if has("jobs") else 0,  # what the Jobs page shows
        # programs as the Programs page lists them: one per program and place, however many sessions it has
        "programs": one("select count(*) from (select 1 from opportunities where is_toronto=1 and kind not like 'job posting%' "
                        "and (date is null or date not like '20%' or substr(date,1,10) >= date('now')) group by kind, title, location)"),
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
# quick picks for people starting out or starting over: (condition, the column it needs, if any)
JOB_PICKS = {"starter": ("starter=1", "starter"), "nodegree": ("no_degree=1", "no_degree"),
             "pay20": ("pay_hour_min>=20", "pay_hour_min"), "parttime": ("type='Part-time'", None),
             "remote": ("mode='Remote'", None), "week": ("posted>=date('now','-7 day')", None)}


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
    jc = job_cols()
    if q.get("pay") == "1":
        conds["pay"] = ("salary is not null and salary!=''", [])
    picks = {k: v for k, v in JOB_PICKS.items() if v[1] is None or v[1] in jc}
    for k, (sql, col) in picks.items():
        if q.get(k) == "1":
            conds[k] = (sql, [])
    words = re.findall(r"\w{2,}", (q.get("q") or "").lower())[:6]
    text = [("lower(title||' '||coalesce(employer,'')||' '||coalesce(category,'')) like ?", [f"%{w}%"]) for w in words]

    def where(skip=None):
        parts = [c for k, c in conds.items() if k != skip] + text
        sql = " and ".join(p for p, _ in parts) or "1=1"
        return sql, [a for _, args in parts for a in args]

    w, args = where()
    total = db().execute(f"select count(*) from jobs where {w}", args).fetchone()[0]
    off = int(q.get("offset") or 0)
    extra = [c for c in ("hours", "schedule", "benefits", "education", "experience", "openings", "starts", "language", "pay_year", "pay_hour_min", "starter", "no_degree") if c in jc]
    near = "case when city='Toronto' then 0 when province='ON' then 1 when mode='Remote' then 2 else 3 end"
    order = (f"(pay_year is null), pay_year desc, {near}" if q.get("sort") == "pay" and "pay_year" in jc else
             f"{near}, (posted is null or posted=''), posted desc")
    items = [dict(r) for r in db().execute(
        f"select title, employer, city, province, province_name, mode, type, salary, posted, category, source, url, url_kind"
        f"{''.join(', ' + c for c in extra)} from jobs where {w} order by {order} limit 30 offset ?", args + [off])]
    facets = {}
    for key, col in list(JOB_FILTERS.items()) + [("city", "city")]:
        fw, fargs = where(key)
        lim = "limit 40" if key == "city" else ""
        facets[key] = [dict(v=r[0], n=r[1]) for r in db().execute(
            f"select {col}, count(*) from jobs where {fw} and {col} is not null and {col}!='' group by 1 order by 2 desc {lim}", fargs)]
    pw, pargs = where("pay")
    facets["pay"] = db().execute(f"select count(*) from jobs where {pw} and salary is not null and salary!=''", pargs).fetchone()[0]
    facets["picks"] = {}
    for k, (sql, col) in picks.items():
        kw, kargs = where(k)
        facets["picks"][k] = db().execute(f"select count(*) from jobs where {kw} and {sql}", kargs).fetchone()[0]
    return {"total": total, "items": items, "facets": facets}


def job_cols():
    return {r[1] for r in db().execute("pragma table_info(jobs)")}


def place_record(r):
    """where the sources disagree (with their names), the last changes to this listing, and when it first appeared"""
    meta = source_meta()
    label = lambda s: source_label(s, meta.get(s, {})) if s else None
    conflicts = []
    try:
        for c in json.loads(r.get("conflicts") or "[]"):
            conflicts.append({"field": c["field"], "values": [{"value": v["value"], "sources": [label(s) for s in v["sources"]]}
                                                             for v in c["values"]]})
    except (ValueError, KeyError, TypeError):
        conflicts = []
    hist, since = [], None
    k = r.get("history_key")
    if k and has("listing_history"):
        for f, old, new, on, src in db().execute("select field, old, new, changed_on, source from listing_history "
                                                 "where key=? order by changed_on desc, rowid desc limit 8", (k,)):
            if f == "listing" and new == "added":
                continue
            hist.append({"field": f, "old": old, "new": new, "on": on,
                         "source": src if src and (src.startswith(("confirmed", "agency", "CRA", "OpenStreetMap", "source"))) else label(src)})
    if k and has("listing_seen"):
        row = db().execute("select first_seen from listing_seen where key=?", (k,)).fetchone()
        since = row[0] if row else None
    return conflicts, hist, since


def enrich(r):
    """the same clean-up the search results get"""
    meta = source_meta().get(r["source_id"], {})
    r["eligibility"] = clean_eligibility(r.get("eligibility"))
    tidy_labels(r)
    r["schedule"] = hours_schedule(r)
    r["website"] = fix_link(r["website"])
    r["source_name"], r["source_url"] = source_label(r["source_id"], meta), meta.get("landing_url")
    return r


def api_service(q):
    """one place or program, with the other programs at the same place, the same organization elsewhere, and similar help nearby"""
    sid = int(q.get("id") or 0)
    if not sid and q.get("key"):  # a permanent link (outreach emails): the listing's key, which survives rebuilds
        k = db().execute("select service_id from services where history_key=? and coalesce(is_duplicate,0)=0", (q["key"],)).fetchone()
        sid = k[0] if k else 0
    row = db().execute(f"select {service_cols()}, is_duplicate, dup_group from services where service_id=?", (sid,)).fetchone()
    if not row:
        return {"error": "not found"}
    if row["is_duplicate"]:  # an old link to a listing that was merged into another
        return api_service({"id": row["dup_group"]})
    r = enrich(dict(row))
    r["conflicts"], r["history"], r["listed_since"] = place_record(r)
    idx = listings()
    loc = r.get("location_id") or sid
    main = idx["main"].get(loc) or r
    here = [enrich({k: v for k, v in x.items() if not k.startswith("_")}) for x in idx["by_loc"].get(loc, []) if x["service_id"] != sid]
    for x in here:
        x["label"] = prog_label(x, main)
    parent = None if main.get("service_id") == sid else {"service_id": main["service_id"], "name": main["name"]}
    srcs = [source_label(s, source_meta().get(s, {})) for s in str(r.get("merged_sources") or r["source_id"]).split(",") if s]
    r["source_names"] = list(dict.fromkeys(srcs))
    if not r.get("hours"):
        h = next((x for x in here if x.get("hours")), None)
        if h:
            r["hours"], r["hours_source"] = h["hours"], h.get("hours_source")
            r["schedule"] = hours_schedule(r)
    elsewhere, related = [], []
    dom = domain(r["website"] or "")
    if dom and dom not in ("toronto.ca", "ontario.ca", "canada.ca", "google.com", "facebook.com", "navigi.ca"):
        seen = {loc}
        for x in idx["rows"]:
            if dom in str(x.get("website") or "") and x["location_id"] not in seen and x.get("address"):
                seen.add(x["location_id"])
                m = idx["main"][x["location_id"]]
                elsewhere.append(enrich({k: v for k, v in m.items() if not k.startswith("_")}))
        elsewhere = elsewhere[:12]
    if r["latitude"]:
        seen = {loc}
        cand = []
        for x in idx["rows"]:
            if x["need"] == r["need"] and x["latitude"] and x["location_id"] not in seen and x["record_current"] != 0 \
                    and abs(x["latitude"] - r["latitude"]) < .05 and abs(x["longitude"] - r["longitude"]) < .07:
                d = km((r["latitude"], r["longitude"]), (x["latitude"], x["longitude"]))
                if d > 0.05:
                    cand.append((d, x["location_id"]))
        for d, l in sorted(cand):
            if l not in seen:
                seen.add(l)
                m = dict({k: v for k, v in idx["main"][l].items() if not k.startswith("_")}, km=round(d, 1))
                related.append(enrich(m))
            if len(related) == 4:
                break
    return {"service": r, "here": here, "parent": parent, "elsewhere": elsewhere, "related": related}


SUGGEST_FILE = HERE.parent / "data" / "suggestions.jsonl"


def listing_now(service_id):
    """the listing as the directory has it now (for checking an organization's correction against)"""
    try:
        row = db().execute("select service_id, name, address, phone, email, website, description, application, hours, "
                           "eligibility, cost, languages from services where service_id=?", (int(service_id),)).fetchone()
    except (TypeError, ValueError):
        return None
    return dict(row) if row else None


FEEDBACK_FILE = HERE.parent / "data" / "feedback.jsonl"
_voted: dict = {}


def save_feedback(body, client):
    """'Was this right?' yes/no for a listing. Kept without any personal information; one answer per listing per
    visitor per day (the visitor's address is only held in memory for that check)."""
    import datetime as _dt
    import time as _t
    sid = str(body.get("service_id") or "")[:12]
    ok = body.get("ok")
    if not sid.isdigit() or ok not in (True, False):
        return {"ok": False}
    now = _t.time()
    for k in [k for k, t in _voted.items() if now - t > 86400]:
        _voted.pop(k, None)
    if (client, sid) in _voted:
        return {"ok": True, "counted": False}
    _voted[(client, sid)] = now
    row = listing_now(sid) or {}
    key = db().execute("select history_key from services where service_id=?", (int(sid),)).fetchone()
    rec = {"at": _dt.datetime.now().isoformat(timespec="seconds"), "service_id": int(sid), "key": key[0] if key else None,
           "name": row.get("name"), "right": bool(ok)}
    with open(FEEDBACK_FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec) + chr(10))
    return {"ok": True, "counted": True}


def save_suggestion(body):
    """'Suggest an update' notes go to a local file for a person to review; nothing is changed automatically."""
    import datetime as _dt
    rec = {"at": _dt.datetime.now().isoformat(timespec="seconds"), "service_id": body.get("service_id"),
           "name": str(body.get("name") or "")[:200], "what": str(body.get("what") or "")[:80],
           "details": str(body.get("details") or "")[:2000], "contact": str(body.get("contact") or "")[:200]}
    import submissions as SUB
    with SUB._lock, open(SUGGEST_FILE, "a", encoding="utf-8") as f:  # the same lock the daily clean-up holds
        f.write(json.dumps(rec) + chr(10))
    return {"ok": True}


def retention_loop():
    """the privacy notice's deletion schedule, applied every day here, where submissions and suggestions are saved"""
    import time as _t
    _t.sleep(120)
    while True:
        try:
            import review_submissions as RS
            RS.purge()
        except Exception as e:  # noqa: BLE001  try again tomorrow; never stop the site
            print(f"retention clean-up failed: {type(e).__name__}: {e}", flush=True)
        _t.sleep(24 * 3600)


def api_care(q):
    """emergency departments and urgent care in Ontario: live waits, official monthly figures, nearest first"""
    r = er_live.report()
    origin = locate(q)
    area = q.get("area") or "toronto"
    for s in r["sites"]:
        s["km"] = round(km(origin, (s["lat"], s["lon"])), 1) if origin and s["lat"] else None
    if area != "ontario":
        if origin and area == "near":
            r["sites"] = [s for s in r["sites"] if s["km"] is not None and s["km"] <= 40]
        else:
            if area == "gta":
                box = (43.40, 44.15, -80.10, -78.75)
                r["sites"] = [s for s in r["sites"] if s["lat"] and box[0] <= s["lat"] <= box[1] and box[2] <= s["lon"] <= box[3]]
            else:  # Toronto: by the city in the address (a box around Toronto takes in Vaughan and Mississauga too)
                towns = {"toronto", "scarborough", "etobicoke", "north york", "east york", "york", "weston"}
                r["sites"] = [s for s in r["sites"] if (s["city"] or "").strip().lower() in towns or ", toronto" in (s["address"] or "").lower()]
    if q.get("kids") == "1":
        r["sites"] = [s for s in r["sites"] if s["kids"]]
    nowait = 10 ** 6
    typical = lambda s: (s["official"] or {}).get("see_doctor_h") or 99
    sort = q.get("sort") or ("near" if origin else "wait")
    if sort == "near" and not origin:
        sort = "wait"
    keys = {"near": lambda s: (s["km"] is None, s["km"] or 0),
            "wait": lambda s: (s["live"]["minutes"] if s["live"] else nowait, typical(s), s["name"]),
            "typical": lambda s: (typical(s), s["live"]["minutes"] if s["live"] else nowait, s["name"]),
            "name": lambda s: s["name"].lower().removeprefix("the ")}
    r["sites"].sort(key=keys.get(sort, keys["wait"]))
    r["origin"], r["sort"] = origin, sort
    return r


EAT_KINDS = {"sit": ("Restaurant", "Restaurant, café or bar", "Pub", "Bar", "Food court"),
             "take": ("Take-out", "Take-out or food shop"), "cafe": ("Café", "Ice cream")}


def api_eat(q):
    """Places to eat (food_places: DineSafe premises that are restaurants, cafés, take-outs, bars): a map, not
    help listings. Those in the map's box (s, w, n, e), or within 2 km of a postal code or location; filter by kind,
    open now, name or cuisine. Today's hours come back as spans for the today strip."""
    if not db().execute("select 1 from sqlite_master where name='food_places'").fetchone():
        return {"places": [], "total": 0}
    origin = locate(q)
    try:
        s, w, n, e = (float(q[k]) for k in ("s", "w", "n", "e"))
    except (KeyError, TypeError, ValueError):
        la, lo = origin or (43.6532, -79.3832)  # Toronto City Hall when nothing is given
        s, n, w, e = la - 0.018, la + 0.018, lo - 0.025, lo + 0.025
    text = (q.get("q") or "").strip().lower()
    # a name or cuisine search looks across the whole city (nearest the map's centre first); otherwise the map's box
    rows = [dict(r) for r in (db().execute("select * from food_places") if text else
                              db().execute("select * from food_places where latitude between ? and ? and longitude between ? and ?",
                                           (s, n, w, e)))]
    kind = q.get("kind") or ""
    if kind in EAT_KINDS:
        rows = [r for r in rows if r["kind"] in EAT_KINDS[kind]]
    if text:
        words = text.split()
        rows = [r for r in rows if all(wd in f"{r['name'] or ''} {r['cuisine'] or ''}".lower() for wd in words)]
    now = now_toronto()
    t, today = now.strftime("%H:%M"), DAYS[now.weekday()]
    to_h = lambda x: int(x[:2]) + int(x[3:5]) / 60
    for r in rows:
        sched = parse_hours(r["hours"]) if r["hours"] else {"kind": "none"}
        spans = sched.get("week", {}).get(today, []) if sched["kind"] in ("weekly", "always") else None
        r["today"] = [[to_h(a), min(24.0, to_h(b) if b > a else 24.0)] for a, b in spans] if spans is not None else None
        r["open_now"] = open_now(r["hours"], now) if r["hours"] else None
        r["closes"] = next((b for a, b in (spans or []) if a <= t < b), None)
        r["opens"] = next((a for a, b in (spans or []) if a > t), None)
        r["km"] = round(km(origin, (r["latitude"], r["longitude"])), 2) if origin else None
        # the whole week, Monday first, for the "Hours this week" list
        r["week"] = ([[d, [[a, b] for a, b in sched["week"].get(d, [])]] for d in DAYS]
                     if sched["kind"] in ("weekly", "always") else None)
    if q.get("open") == "1":
        rows = [r for r in rows if r["open_now"]]
    centre = origin or ((s + n) / 2, (w + e) / 2)
    rows.sort(key=lambda r: km(centre, (r["latitude"], r["longitude"])))
    # every place found is sent: the list (in pages) and the map show the same places
    return {"places": rows[:2500], "total": len(rows), "with_hours": sum(1 for r in rows if r["hours"]),
            "searched_city": bool(text), "today": today,
            "origin": origin, "now": now.strftime("%H:%M"), "now_h": round(now.hour + now.minute / 60, 2)}


ROUTES = {"/api/eat": api_eat, "/api/care": api_care, "/api/names": api_names, "/api/topics": api_topics, "/api/service": api_service, "/api/jobs": api_jobs, "/api/services": api_services, "/api/needs": api_needs, "/api/opportunities": api_opportunities, "/api/stats": api_stats}
STATIC = {"/": "index.html", "/index.html": "index.html"}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def visitor(self):
        """who sent the request, for rate limits only (never stored with a listing or shown)"""
        if TRUST_PROXY:
            fwd = (self.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
            if fwd:
                return fwd
        return self.client_address[0]

    def send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        if path not in ("/api/suggest", "/api/submit", "/api/feedback"):
            return self.send(404, b"not found", "text/plain")
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n > 40000:
                return self.send(413, b'{"ok": false, "errors": ["That is too long."]}', "application/json")
            body = json.loads(self.rfile.read(n) or b"{}")
            if path == "/api/feedback":
                return self.send(200, json.dumps(save_feedback(body, self.visitor())).encode(), "application/json")
            if path == "/api/submit":  # jobs and programs from employers and agencies: kept for a person to review
                import submissions as SUB
                return self.send(200, json.dumps(SUB.submit(body, self.visitor(), lookup=listing_now)).encode(),
                                 "application/json")
            self.send(200, json.dumps(save_suggestion(body)).encode(), "application/json")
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
        elif u.path.startswith("/static/"):  # our own copies of the font and the map code (no outside service sees visits)
            root = (HERE / "static").resolve()
            f = (root / urllib.parse.unquote(u.path[len("/static/"):])).resolve()
            types = {".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".woff2": "font/woff2",
                     ".png": "image/png", ".svg": "image/svg+xml", ".txt": "text/plain; charset=utf-8"}
            if root in f.parents and f.is_file() and f.suffix in types:
                self.send_response(200)
                self.send_header("Content-Type", types[f.suffix])
                self.send_header("Cache-Control", "public, max-age=604800")
                self.end_headers()
                self.wfile.write(f.read_bytes())
            else:
                self.send(404, b"not found", "text/plain")
        else:
            self.send(404, b"not found", "text/plain")


if __name__ == "__main__":
    print(f"City Resources portal on http://{HOST}:{PORT}  (data: {DB})", flush=True)
    threading.Thread(target=lambda: api_topics({}), daemon=True).start()
    er_live.start()  # emergency waits: live every 15 minutes, official monthly figures daily  # build the search index now, not on the first visit
    threading.Thread(target=retention_loop, daemon=True).start()
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
