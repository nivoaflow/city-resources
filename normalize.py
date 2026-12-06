"""Stage 2: build analysis tables from the raw tables loaded by collect.py.

Creates in data/city_resources.db:
  services          one row per service location (directory-type sources), with hours where published
  opportunities     current jobs, programs, courses and learning events
  source_freshness  how recent each source's records are
  need_coverage     per need category: what open/public data covers in Toronto (no 211)
  gap_claims        the report's gap claims checked against this data

Sources missing from the database (not collected, skipped, failed) are left out quietly.
The 211 extract is used only if it was collected with `collect.py --include-211`.

Run:  python -I normalize.py
"""
from __future__ import annotations

import datetime as dt
import json
import re
import sqlite3
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent
DB = ROOT / "data" / "city_resources.db"
AS_OF = dt.date.today()
TORONTO = {"toronto", "north york", "scarborough", "etobicoke", "east york", "york"}
# Ontario college codes assumed to be Toronto-based (Centennial, George Brown, Humber, Seneca).
TORONTO_COLLEGES = {"CENT", "GRBR", "HUMB", "SENE"}

NEEDS = [
    ("housing_shelter", "Housing & shelter"),
    ("food", "Food & meals"),
    ("health", "Health"),
    ("mental_health_addictions", "Mental health & addictions"),
    ("legal", "Legal help"),
    ("income_financial", "Income & financial help"),
    ("government_services", "Government services & ID"),
    ("settlement_newcomer", "Settlement & newcomers"),
    ("employment", "Employment services"),
    ("education_training", "Education & training"),
    ("disability", "Disability supports"),
    ("child_family", "Child & family"),
    ("indigenous", "Indigenous services"),
    ("community_hub", "Community hubs & recreation"),
]

TOPIC_NEED = {
    "aboriginal-youth-services": "indigenous", "transitional-housing": "housing_shelter",
    "employment-resources": "employment", "mental-health": "mental_health_addictions",
    "parenting-programs": "child_family", "lgbtq-resources": "community_hub",
    "recreation": "community_hub", "educational-support": "education_training",
    "financial-services": "income_financial", "health-services": "health",
    "refugee-housing": "housing_shelter", "legal-justice-support": "legal",
    "concurrent-disorder-programs": "mental_health_addictions",
    "disability-supports-services": "disability",
    "newcomer-settlement-services": "settlement_newcomer",
    "substance-use-treatment": "mental_health_addictions",
    "adult-education-upgrading": "education_training", "affordable-housing-access": "housing_shelter",
    "alternative-adult-education": "education_training", "sexual-health-services": "health",
    "housing-eviction-help": "housing_shelter", "legal-support-advocacy": "legal",
    "life-skills-training": "education_training",
}

CAREER_EVENTS = re.compile(
    r"Computer Basics|Conversation Circles|Personal Finance|Personal Development|Career|Job|"
    r"Employment|Newcomer|Coding|Artificial Intelligence|Business|Entrepreneur|ESL|Resume",
    re.I)


def q(con, sql):
    return pd.read_sql_query(sql, con)


def has(con, table):
    return con.execute("select 1 from sqlite_master where type='table' and name=?", (table,)).fetchone() is not None


def point(geom):
    try:
        c = json.loads(geom)["coordinates"]
        while isinstance(c[0], list):
            c = c[0]
        return float(c[1]), float(c[0])
    except Exception:
        return None, None


def num(x):
    try:
        f = float(x)
        return f if f == f else None
    except (TypeError, ValueError):
        return None


def strip_html(s):
    if not isinstance(s, str):
        return s
    m = re.search(r'href="([^"]+)"', s)
    return m.group(1) if m else re.sub(r"<[^>]+>", "", s).strip()


def is_toronto(city):
    return isinstance(city, str) and city.strip().lower() in TORONTO


def toronto_postal(pc):
    return isinstance(pc, str) and pc.strip().upper().startswith("M")


def filled(s):
    return isinstance(s, str) and s.strip() not in ("", "None", "nan")


def build_services(con, src):
    rows = []

    def add(**k):
        base = dict(source_id=None, name=None, program=None, need=None, address=None,
                    city=None, postal_code=None, latitude=None, longitude=None, phone=None,
                    website=None, eligibility=None, application=None, hours=None,
                    has_availability=0, available_units=None, last_updated=None, is_toronto=0)
        base.update(k)
        rows.append(base)

    if has(con, "raw_tor_211_legacy"):  # only when collected with --include-211
        for r in q(con, "select * from raw_tor_211_legacy").itertuples():
            lat, lon = point(r.geometry)
            add(source_id="tor_211_legacy", name=r.agency_name, program=r.topic,
                need=TOPIC_NEED.get(r.topic), address=r.address_full, city="Toronto",
                postal_code=r.postal_code, latitude=lat, longitude=lon, phone=r.office_phone,
                website=strip_html(r.website), eligibility=r.eligibility, application=r.application,
                hours=r.hours, last_updated=str(r.date_updated)[:10], is_toronto=1)

    if has(con, "raw_tor_shelter_occupancy"):
        sh = q(con, "select * from raw_tor_shelter_occupancy")
        latest = sh["occupancy_date"].max()
        for r in sh[sh["occupancy_date"] == latest].itertuples():
            free = sum(v for v in (num(r.unoccupied_beds), num(r.unoccupied_rooms)) if v)
            add(source_id="tor_shelter_occupancy", name=r.organization_name, program=r.program_name,
                need="housing_shelter", address=r.location_address, city=r.location_city,
                postal_code=r.location_postal_code, has_availability=1, available_units=free,
                eligibility=f"{r.sector} - {r.program_model}", hours="Overnight", last_updated=latest,
                is_toronto=1)  # every program is in the City of Toronto shelter system

    if has(con, "raw_tor_community_centres"):
        for r in q(con, "select * from raw_tor_community_centres").itertuples():
            lat, lon = point(r.geometry)
            add(source_id="tor_community_centres", name=r.association_of_community_centre_name,
                need="community_hub", address=r.address, city="Toronto", postal_code=r.postal_code,
                latitude=lat, longitude=lon, phone=r.phone, website=strip_html(r.website),
                hours=r.hours, last_updated=r.currency, is_toronto=1)

    if has(con, "raw_tor_libraries"):
        for r in q(con, "select * from raw_tor_libraries where physicalbranch='1'").itertuples():
            add(source_id="tor_libraries", name=f"Toronto Public Library - {r.branchname}",
                need="community_hub", address=r.address, city="Toronto", postal_code=r.postalcode,
                latitude=num(r.lat), longitude=num(r.long), phone=r.telephone,
                website=r.website, hours=r.hours, last_updated=src.get("tor_libraries"), is_toronto=1)

    if has(con, "raw_tor_rec_locations"):
        for r in q(con, "select * from raw_tor_rec_locations").itertuples():
            addr = " ".join(str(x) for x in [r.street_no, r.street_no_suffix, r.street_name, r.street_type, r.street_direction] if filled(x))
            add(source_id="tor_rec_locations", name=r.location_name, program=r.location_type, need="community_hub",
                address=addr, city="Toronto", postal_code=r.postal_code, eligibility=r.accessibility,
                last_updated=src.get("tor_rec_locations"), is_toronto=1)

    if has(con, "raw_tor_child_care"):
        for r in q(con, "select * from raw_tor_child_care").itertuples():
            lat, lon = point(r.geometry)
            run = dt.datetime.strptime(r.run_date, "%d%b%y").date().isoformat()
            add(source_id="tor_child_care", name=r.loc_name, need="child_family", address=r.address,
                city="Toronto", postal_code=r.pcode, latitude=lat, longitude=lon, phone=r.phone,
                eligibility=f"Subsidy: {r.subsidy}; spaces: {r.totspace}", last_updated=run, is_toronto=1)

    if has(con, "raw_on_settlement_agencies"):
        for r in q(con, "select * from raw_on_settlement_agencies").itertuples():
            add(source_id="on_settlement_agencies", name=r.organization, need="settlement_newcomer",
                address=r.address, city=r.city, postal_code=r.postal_code, website=r.website,
                last_updated=src.get("on_settlement_agencies"), is_toronto=int(is_toronto(r.city)))

    if has(con, "raw_on_earlyon"):
        for r in q(con, "select * from raw_on_earlyon").itertuples():
            tor = "toronto" in str(r.service_system_managers).lower()
            add(source_id="on_earlyon", name=r.name_of_location, need="child_family",
                address=r.street_address, city=r.municipality_city_town, postal_code=r.postal_code,
                last_updated=src.get("on_earlyon"), is_toronto=int(tor))

    if has(con, "raw_on_es_providers_2019"):
        for r in q(con, "select * from raw_on_es_providers_2019").itertuples():
            add(source_id="on_es_providers_2019", name=r.service_provider_name, program=r.program,
                need="employment", address=r.site_street_address, city=r.site_city,
                postal_code=r.site_postal_code, last_updated=src.get("on_es_providers_2019"),
                is_toronto=int(is_toronto(r.site_city)))

    if has(con, "raw_food_dailybread"):
        for r in q(con, "select * from raw_food_dailybread").itertuples():
            add(source_id="food_dailybread", name=r.name, program="Food bank (Daily Bread member)", need="food",
                address=r.address, city=r.city, postal_code=r.postal_code, latitude=num(r.latitude),
                longitude=num(r.longitude), website=r.website, hours=r.hours or None,
                eligibility=r.closed_note or None, last_updated=src.get("food_dailybread"),
                is_toronto=int(is_toronto(r.city) or toronto_postal(r.postal_code)))

    if has(con, "raw_food_feedontario"):
        for r in q(con, "select * from raw_food_feedontario").itertuples():
            add(source_id="food_feedontario", name=r.name, program="Food bank (Feed Ontario member)", need="food",
                address=", ".join(x for x in [r.address, r.address2] if filled(x)), city=r.city, postal_code=r.zip,
                latitude=num(r.lat), longitude=num(r.lng), phone=r.phone, website=r.url, hours=r.hours or None,
                last_updated=src.get("food_feedontario"), is_toronto=int(is_toronto(r.city) or toronto_postal(r.zip)))

    if has(con, "raw_food_nyh_agencies"):
        for r in q(con, "select * from raw_food_nyh_agencies").itertuples():
            add(source_id="food_nyh_agencies", name=r.name, program="Food program (North York Harvest member agency)",
                need="food", city="Toronto", last_updated=src.get("food_nyh_agencies"), is_toronto=1)

    if has(con, "raw_legal_cleo_toronto"):
        for r in q(con, "select * from raw_legal_cleo_toronto").itertuples():
            add(source_id="legal_cleo_toronto", name=r.name, program=f"Community legal clinic ({r.region or 'Toronto area'})",
                need="legal", address=r.address, postal_code=r.postal_code, phone=r.phone,
                website=r.website, last_updated=src.get("legal_cleo_toronto"), is_toronto=int(toronto_postal(r.postal_code)))

    if has(con, "raw_gov_serviceontario"):
        so = q(con, "select * from raw_gov_serviceontario")
        for r in so.itertuples():
            add(source_id="gov_serviceontario", name=f"ServiceOntario - {r.name}", program="Health card, driver's licence, ID, birth certificates",
                need="government_services", address=r.street, city=r.city, postal_code=getattr(r, "postal_code", None),
                latitude=num(r.latitude), longitude=num(r.longitude), phone=getattr(r, "phone", None), website=r.url,
                last_updated=src.get("gov_serviceontario"), is_toronto=int(is_toronto(r.city)))

    if has(con, "raw_gov_service_canada"):
        for r in q(con, "select * from raw_gov_service_canada").itertuples():
            add(source_id="gov_service_canada", name=r.name, program="EI, CPP/OAS, SIN, passports",
                need="income_financial", address=r.address, city="Toronto", hours=r.hours,
                last_updated=src.get("gov_service_canada"), is_toronto=1)

    if has(con, "raw_health_odhf"):
        for r in q(con, "select * from raw_health_odhf").itertuples():
            add(source_id="health_odhf", name=str(r.facility_name).title(), program=r.odhf_facility_type or r.source_facility_type,
                need="health", address=" ".join(x for x in [r.street_no, r.street_name] if filled(x)) or None,
                city=str(r.city).title() if filled(r.city) else None, postal_code=r.postal_code,
                latitude=num(r.latitude), longitude=num(r.longitude), last_updated=src.get("health_odhf"),
                is_toronto=int(str(r.csdname).lower() == "toronto"))

    if has(con, "raw_edu_odef"):
        ed = q(con, "select * from raw_edu_odef")
        for r in ed.itertuples():
            post = str(r.isced4plus) == "1"
            add(source_id="edu_odef", name=r.facility_name,
                program=("Post-secondary" if post else "School") + f" ({r.facility_type})", need="education_training",
                address=r.full_addr, city=r.city, postal_code=r.postal_code, latitude=num(r.latitude),
                longitude=num(r.longitude), last_updated=src.get("edu_odef"),
                is_toronto=int(str(r.csdname).lower() == "toronto"))

    df = pd.DataFrame(rows)
    df.to_sql("services", con, if_exists="replace", index_label="service_id")
    return df


def build_opportunities(con, src):
    frames = []

    def frame(source_id, kind, title, category, location, date, detail, is_tor, url=None):
        frames.append(pd.DataFrame({"source_id": source_id, "kind": kind, "title": title, "category": category,
                                    "location": location, "date": date, "detail": detail, "url": url,
                                    "is_toronto": is_tor}))

    if has(con, "raw_fed_jobbank"):
        cols = [r[1] for r in con.execute("pragma table_info(raw_fed_jobbank)")]
        where = "where is_latest=1" if "is_latest" in cols else ""
        jb = q(con, "select job_title, noc21_code_name, city, economic_region, first_posting_date, "
                    f"education_los from raw_fed_jobbank {where}")
        frame("fed_jobbank", "job posting", jb.job_title, jb.noc21_code_name, jb.city.fillna(jb.economic_region),
              jb.first_posting_date.str.replace("/", "-"), jb.education_los,
              jb.economic_region.fillna("").str.startswith("Toronto").astype(int))

    if has(con, "raw_ats_boards"):
        at = q(con, "select * from raw_ats_boards")
        if len(at):
            frame("ats_boards", "job posting (employer board)", at.title, at.platform, at.location, at.posted,
                  at.company_token, at.is_toronto.astype(int), at.url)

    if has(con, "raw_city_jobs"):
        cj = q(con, "select * from raw_city_jobs")
        frame("city_jobs", "job posting (City of Toronto)", cj.title, cj.job_stream, cj.location,
              pd.to_datetime(cj.date, errors="coerce").dt.strftime("%Y-%m-%d"), cj.position_type, 1, cj.url)

    for sid, kind in [("adzuna_toronto", "job posting (Adzuna)"), ("jooble_toronto", "job posting (Jooble)"),
                      ("careerjet_toronto", "job posting (Careerjet)")]:
        if has(con, f"raw_{sid}"):
            t = q(con, f"select * from raw_{sid}")
            if len(t):
                date = t.get("created", t.get("updated", t.get("date")))
                frame(sid, kind, t.title, t.get("category", t.get("type")), t.location, date, t.get("company"), 1, t.get("url"))

    if has(con, "raw_on_college_programs"):
        cp = q(con, "select * from raw_on_college_programs")
        frame("on_college_programs", "college program", cp.aps_title, cp.cip_title_english, cp.college,
              src.get("on_college_programs"), cp.credential_type_english, cp.college.isin(TORONTO_COLLEGES).astype(int))

    if has(con, "raw_tor_library_events"):
        ev = q(con, "select * from raw_tor_library_events")
        career = ev.eventtypes.fillna("").str.contains(CAREER_EVENTS) | ev.title.fillna("").str.contains(CAREER_EVENTS)
        frame("tor_library_events", "library program", ev.title, ev.eventtypes, ev.locationname, ev.startdatelocal,
              career.map({True: "career, digital or newcomer", False: "general"}), 1)

    locname = dict(con.execute("select location_id, location_name from raw_tor_rec_locations").fetchall()) \
        if has(con, "raw_tor_rec_locations") else {}
    if has(con, "raw_tor_rec_registered"):
        rp = q(con, "select * from raw_tor_rec_registered")
        frame("tor_rec_registered", "recreation course", rp.course_title, rp.program_category, rp.location_id.map(locname).fillna(rp.location_id),
              rp.from_to, rp.days_of_the_week, 1, rp.activity_url)

    if has(con, "raw_tor_rec_dropin"):
        dp = q(con, "select * from raw_tor_rec_dropin")
        frame("tor_rec_dropin", "recreation drop-in", dp.course_title, dp.section, dp.location_id.map(locname).fillna(dp.location_id),
              dp.first_date, dp.dayoftheweek + " " + dp.start_hour.astype(str) + ":" + dp.start_minute.astype(str).str.zfill(2)
              + ", ages " + dp.age_min.fillna("").astype(str) + "-" + dp.age_max.fillna("").astype(str), 1)

    if has(con, "raw_tor_youth_employment"):
        ye = q(con, "select * from raw_tor_youth_employment")
        frame("tor_youth_employment", "youth hiring program", ye.program_or_job_source, ye.job_type,
              ye.city_division_agency, ye.reporting_year, "youth employed: " + ye.total_youth_employed.astype(str), 1)

    df = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    df.to_sql("opportunities", con, if_exists="replace", index_label="opportunity_id")
    return df


def record_dates(con):
    """Return {source_id: (min_date, max_date, basis)} using per-record dates where available."""
    out = {}

    def one(sql, sid, basis):
        try:
            a, b = con.execute(sql).fetchone()
            if b:
                out[sid] = (a, b, basis)
        except sqlite3.Error:
            pass

    one("select min(substr(date_updated,1,10)), max(substr(date_updated,1,10)) from raw_tor_211_legacy", "tor_211_legacy", "record date_updated")
    one("select min(occupancy_date), max(occupancy_date) from raw_tor_shelter_occupancy", "tor_shelter_occupancy", "occupancy_date")
    one("select min(date), max(date) from raw_tor_central_intake_calls", "tor_central_intake_calls", "date")
    one("select min(currency), max(currency) from raw_tor_community_centres", "tor_community_centres", "currency")
    one("select min(substr(lastupdatedon,1,10)), max(substr(lastupdatedon,1,10)) from raw_tor_library_events", "tor_library_events", "lastupdatedon")
    one("select min(replace(first_posting_date,'/','-')), max(replace(first_posting_date,'/','-')) from raw_fed_jobbank", "fed_jobbank", "first_posting_date")
    one("select min(posted), max(posted) from raw_ats_boards", "ats_boards", "posted")
    if has(con, "raw_tor_shelter_flow"):
        fl = [dt.datetime.strptime(x, "%b-%y").date() for (x,) in con.execute("select date_mmm_yy from raw_tor_shelter_flow")]
        out["tor_shelter_flow"] = (min(fl).isoformat(), max(fl).isoformat(), "month")
    if has(con, "raw_tor_child_care"):
        rd = con.execute("select max(run_date) from raw_tor_child_care").fetchone()[0]
        d = dt.datetime.strptime(rd, "%d%b%y").date().isoformat()
        out["tor_child_care"] = (d, d, "run_date")
    if has(con, "raw_city_jobs"):
        ds = pd.to_datetime(q(con, "select date from raw_city_jobs").date, errors="coerce").dropna()
        if len(ds):
            out["city_jobs"] = (ds.min().date().isoformat(), ds.max().date().isoformat(), "posting date")
    return out


def band(days):
    if days is None:
        return "unknown"
    if days <= 31:
        return "current (<=1 month)"
    if days <= 365:
        return "recent (<=1 year)"
    if days <= 3 * 365:
        return "aging (1-3 years)"
    return "stale (>3 years)"


def build_freshness(con):
    src = q(con, "select * from sources where status='loaded'")
    rd = record_dates(con)
    rows = []
    for r in src.itertuples():
        mn, mx, basis = rd.get(r.source_id, (None, r.publisher_last_updated or None, "publisher metadata / fetch date"))
        if r.source_id == "on_es_providers_2019":
            mx, basis = "2019-12-31", "resource last modified (pre-IES)"
        if r.source_id == "tor_youth_employment":
            mx, basis = "2025-12-31", "reporting_year 2025"
        if r.source_id == "health_odhf":
            mx, basis = "2020-08-07", "ODHF v1.1 release"
        days = (AS_OF - dt.date.fromisoformat(mx[:10])).days if mx else None
        rows.append(dict(source_id=r.source_id, name=r.name, category=r.category, rows=r.row_count,
                         update_frequency=r.update_frequency, retired=r.retired, oldest=mn, newest=mx,
                         date_basis=basis, age_days=days, freshness=band(days), licence=r.licence,
                         landing_url=r.landing_url))
    df = pd.DataFrame(rows)
    df.to_sql("source_freshness", con, if_exists="replace", index=False)
    return df


def build_need_coverage(con, services, fresh, opps):
    age = dict(zip(fresh.source_id, fresh.age_days))
    ot = opps[opps.is_toronto == 1] if len(opps) else opps
    opp_count = {
        "employment": int(ot.kind.str.startswith("job posting").sum()) if len(ot) else 0,
        "education_training": int(ot.kind.isin(["college program", "library program"]).sum()) if len(ot) else 0,
        "community_hub": int(ot.kind.str.startswith("recreation").sum()) if len(ot) else 0,
    }
    s = services[services.is_toronto == 1].copy()
    s["current"] = s.source_id.map(lambda x: (age.get(x) if age.get(x) is not None else 99999) <= 365)
    s["named_only"] = s.address.isna() & s.latitude.isna()
    rows = []
    for need, label in NEEDS:
        sub = s[s.need == need]
        cur, old = sub[sub.current], sub[~sub.current]
        avail = int(sub[(sub.has_availability == 1) & sub.current].shape[0])
        hours = sum(1 for h in cur.hours if filled(h))
        legacy211 = int((sub.source_id == "tor_211_legacy").sum())
        located = cur[~cur.named_only]
        if len(located) and avail:
            status, verdict = "covered", "Current locations, hours and daily availability"
        elif len(located):
            verdict = "Current locations" + (f", hours for {hours}" if hours else " (no hours)")
            status = "covered"
        elif len(cur):
            status, verdict = "partial", "Current names only (no addresses)"
        elif len(old):
            status, verdict = "stale", "Only data older than a year"
        elif opp_count.get(need):
            status, verdict = "partial", "No service locations, but current jobs/programs"
        else:
            status, verdict = "none", "No public data found - needs own curation (or 211)"
        if status in ("stale", "none") and opp_count.get(need):
            status, verdict = "partial", verdict + "; current jobs/programs exist"
        rows.append(dict(need=need, label=label, status=status, current_toronto=len(cur), stale_toronto=len(old),
                         with_hours=hours, with_live_availability=avail, current_opportunities=opp_count.get(need, 0),
                         legacy_211_records=legacy211, current_sources=", ".join(sorted(cur.source_id.unique())),
                         stale_sources=", ".join(sorted(old.source_id.unique())), verdict=verdict))
    df = pd.DataFrame(rows)
    df.to_sql("need_coverage", con, if_exists="replace", index=False)
    return df


def build_gap_claims(con, services, opps, cov, fresh):
    covered = int((cov.status == "covered").sum())
    missing = ", ".join(cov[cov.status == "none"].label)
    shelters = services[(services.source_id == "tor_shelter_occupancy")]
    k = lambda kind: int(((opps.kind == kind) & (opps.is_toronto == 1)).sum()) if len(opps) else 0
    jobs_tor = k("job posting")
    ats_tor = k("job posting (employer board)")
    fh = con.execute("select count from raw_freehire_toronto where facet='total'").fetchone() if has(con, "raw_freehire_toronto") else None
    fh_tor = int(fh[0]) if fh else 0
    food = services[(services.need == "food") & (services.is_toronto == 1)]
    claims = [
        ("A useful directory can be built without 211", "Project decision (Dec 2026)",
         f"Public data covers {covered} of {len(cov)} need categories in Toronto with current locations. Nothing public found for: {missing or 'none'}. Health facility data (StatCan 2020) is aging.",
         "PARTLY TRUE - enough for a pilot; gaps need own curation with partner agencies"),
        ("Referral procedures are rarely captured", "Gap analysis (original wording)",
         "211's API documents ApplicationProcess and DocumentsRequired fields. Without 211, no public source carries referral steps; they would be collected from partner agencies.",
         "CORRECTED - 211 has the fields; without 211 the gap is real and must be filled by the pilot"),
        ("Live availability is missing", "Underserved feature",
         f"Toronto publishes daily occupancy for {len(shelters)} shelter programs ({int((shelters.available_units > 0).sum())} with free beds/rooms on the latest day). No availability data found for any other need.",
         "PARTLY TRUE - solved for shelters, open for everything else"),
        ("Tracked referrals between non-health agencies", "Core gap / wedge",
         "No open dataset or public tool records inter-agency referrals. Evidence is desk research (Caredove is health-focused; 211 is information & referral only).",
         "PLAUSIBLE, UNVERIFIED - only discovery interviews can confirm the pain"),
        ("Student and job-seeker opportunities are underserved", "Portal 2 premise",
         f"This run collected {jobs_tor:,} current Job Bank postings in the Toronto region and {ats_tor:,} Toronto roles from employer boards; freehire counts {fh_tor:,} open Toronto postings; plus college programs, library and recreation programs, Magnet and Riipen.",
         "FALSE - well served; integrate rather than build"),
        ("AI-powered resource search would differentiate", "Other summary's feature list",
         "211 API v2 already offers AI-embedding and natural-language search (beta) for Ontario; nuAmple/Lemy offers free AI search to frontline workers.",
         "FALSE - a commodity feature"),
        ("Food banks and meal programs can be listed without 211", "Implied by directory plans",
         f"{len(food)} Toronto food programs found: Daily Bread's public map (locations + hours), Feed Ontario's locator, North York Harvest's agency list (names only). Not open-licensed; ask the food banks before reuse.",
         "TRUE - from food bank locators, with permission"),
    ]
    df = pd.DataFrame(claims, columns=["claim", "where_it_came_from", "evidence", "verdict"])
    df.to_sql("gap_claims", con, if_exists="replace", index=False)
    return df


def main():
    con = sqlite3.connect(DB)
    src = dict(con.execute("select source_id, publisher_last_updated from sources").fetchall())
    services = build_services(con, src)
    opps = build_opportunities(con, src)
    fresh = build_freshness(con)
    cov = build_need_coverage(con, services, fresh, opps)
    claims = build_gap_claims(con, services, opps, cov, fresh)
    jb_hist = con.execute("select count(*), count(distinct month) from raw_fed_jobbank").fetchone() if has(con, "raw_fed_jobbank") else (0, 0)
    con.execute("DROP TABLE IF EXISTS meta")
    con.execute("CREATE TABLE meta(key TEXT, value TEXT)")
    con.executemany("INSERT INTO meta VALUES(?,?)", [
        ("as_of", AS_OF.isoformat()), ("built_at", dt.datetime.now().isoformat(timespec="seconds")),
        ("uses_211", "yes" if has(con, "raw_tor_211_legacy") else "no"),
        ("jobbank_history_rows", str(jb_hist[0])), ("jobbank_history_months", str(jb_hist[1]))])
    con.commit()
    print(f"services={len(services)} (Toronto {int(services.is_toronto.sum())}) opportunities={len(opps)}")
    print(fresh[["source_id", "rows", "newest", "freshness"]].to_string(index=False))
    print(cov[["label", "status", "current_toronto", "with_hours", "current_opportunities", "verdict"]].to_string(index=False))
    print(claims[["claim", "verdict"]].to_string(index=False))


if __name__ == "__main__":
    main()
