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
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))  # -I leaves the script folder off the path (tidy.py, pay.py, build_jobs.py)
DB = ROOT / "data" / "city_resources.db"
AS_OF = dt.date.today()
TORONTO = {"toronto", "north york", "scarborough", "etobicoke", "east york", "york"}
# Ontario college codes assumed to be Toronto-based (Centennial, George Brown, Humber, Seneca).
TORONTO_COLLEGES = {"CENT", "GRBR", "HUMB", "SENE"}
# TRIEC Mentoring Partnership partners: web address -> (organization name, in Toronto)
TRIEC_PARTNERS = {
    "accesemployment.ca": ("ACCES Employment", 1), "achev.ca": ("Achev", 1), "costi.org": ("COSTI Immigrant Services", 1),
    "culturelink.ca": ("CultureLink", 1), "dixiebloor.ca": ("Dixie Bloor Neighbourhood Centre", 0),
    "unemployedhelp.on.ca": ("Durham Region Unemployed Help Centre", 0), "humber.ca": ("Humber College", 1),
    "jvstoronto.org": ("JVS Toronto", 1), "springboardservices.ca": ("Springboard", 1),
    "tno-toronto.org": ("TNO - The Neighbourhood Organization", 1), "woodgreen.org": ("WoodGreen Community Services", 1),
    "ymcagta.org": ("YMCA of Greater Toronto", 1),
    "continuing.torontomu.ca": ("The Chang School of Continuing Education, Toronto Metropolitan University", 1),
    "collegeboreal.ca": ("Collège Boréal", 1), "nych.ca": ("North York Community House", 1),
    "polycultural.org": ("Polycultural Immigrant and Community Services", 1), "thestorefront.org": ("East Scarborough Storefront", 1),
    "tropicanacommunity.org": ("Tropicana Community Services", 1),
}
COLLEGES = {"ALGO": "Algonquin College", "BORE": "Collège Boréal", "CAMB": "Cambrian College", "CANA": "Canadore College",
            "CENT": "Centennial College", "CONF": "Confederation College", "CONS": "Conestoga College",
            "DURH": "Durham College", "FANS": "Fanshawe College", "GEOR": "Georgian College", "GRBR": "George Brown College",
            "HUMB": "Humber Polytechnic", "LACI": "La Cité", "LAMB": "Lambton College", "LOYT": "Loyalist College",
            "MOHA": "Mohawk College", "NIAG": "Niagara College", "NORT": "Northern College", "SAUL": "Sault College",
            "SENE": "Seneca Polytechnic", "SHER": "Sheridan College", "SLAW": "St. Lawrence College",
            "SSFL": "Fleming College", "STCL": "St. Clair College"}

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

# Name/program keywords that also place a service in a second need category.
TAGS = {
    "indigenous": r"\b(?:aboriginal|indigenous|native|anishnawbe|anishinaabe|m[ée]tis|inuit|first nations?|two[- ]spirit|wigwamen|miziwe|na-me-res|nishnawbe)\b",
    "mental_health_addictions": r"mental health|addiction|substance use|crisis|wellness hub|psychiatr|harm reduction|withdrawal management|\bcamh\b|\bcmha\b",
    "disability": r"disabilit|autism|\bdeaf|\bblind|\bcnib\b|developmental|march of dimes|\bodsp\b|special needs|surrey place",
    "food": r"food bank|meal program|community kitchen|food (?:program|hub|market|pantry)",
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


POSTAL_RX = re.compile(r"\b[A-Z]\d[A-Z] ?\d[A-Z]\d\b")


def strip_tags_n(s):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", str(s or ""))).strip()


def filled(s):
    return isinstance(s, str) and s.strip() not in ("", "None", "nan")


# ---- item 6: geocoding by City of Toronto address points, and duplicate grouping ----------------

SUFFIX = {"street": "st", "avenue": "ave", "road": "rd", "boulevard": "blvd", "drive": "dr", "crescent": "cres",
          "court": "crt", "place": "pl", "parkway": "pkwy", "square": "sq", "terrace": "terr", "circle": "crcl",
          "lane": "lane", "trail": "trl", "gardens": "gdns", "heights": "hts", "highway": "hwy", "gate": "gt",
          "east": "e", "west": "w", "north": "n", "south": "s", "saint": "st"}


def street_key(addr):
    """'2001 Sheppard Avenue East, Suite 201' -> '2001 sheppard ave e' (house number + normalised street)."""
    if not isinstance(addr, str):
        return None
    a = addr.lower().replace(".", " ")
    a = re.sub(r"^\s*(?:suite|unit|ste|apt|room|floor|fl|#)\s*[\w-]+\s*,?\s*", "", a)  # "Suite 106, 245 Fairview Mall Dr"
    a = re.split(r",|\b(?:suite|unit|ste|floor|fl|room|rm|apt|po box)\b|#", a)[0]
    m = re.match(r"\s*(?:\d+[a-z]?\s*-\s*)?(\d+)[a-z]?\s+(.+)", a)
    if not m:
        return None
    words = [SUFFIX.get(w, w) for w in re.findall(r"[a-z0-9']+", m.group(2))]
    words = [w for w in words if w not in ("toronto", "ontario", "on", "canada")]
    if len(words) > 1 and words[0] == "rue":  # the French copy of an address: "519 rue Church" = "519 Church St"
        words = words[1:] + ["st"]
    return f"{m.group(1)} {' '.join(words)}".strip() if words else None


def geocode_toronto(con, df):
    """Fill missing coordinates for Toronto services from the City's address points (exact street-address match)."""
    if not has(con, "raw_tor_address_points") or not len(df):
        return df, 0
    cols = [r[1] for r in con.execute("pragma table_info(raw_tor_address_points)")]
    num_c = next((c for c in cols if c in ("address_number", "lo_num")), None)
    st_c = next((c for c in cols if c in ("linear_name_full", "linear_name_full_legal")), None)
    geo_c = next((c for c in cols if c == "geometry"), None)
    if not (num_c and st_c and geo_c):
        return df, 0
    idx = {}
    for n, st, g in con.execute(f"select {num_c}, {st_c}, {geo_c} from raw_tor_address_points"):
        k = street_key(f"{n} {st}")
        if k and k not in idx:
            idx[k] = g
    need = df.latitude.isna() & (df.is_toronto == 1)
    hits = 0
    for i in df.index[need]:
        k = street_key(df.at[i, "address"])
        g = idx.get(k) if k else None
        if g:
            lat, lon = point(g)
            if lat:
                df.at[i, "latitude"], df.at[i, "longitude"], df.at[i, "geo_source"] = lat, lon, "City address points"
                hits += 1
    return df, hits


STOP = {"the", "inc", "of", "and", "toronto", "centre", "center", "services", "service", "community", "ltd", "corporation", "-"}


def name_tokens(n):
    return {w for w in re.findall(r"[a-z0-9]+", str(n).lower()) if w not in STOP and len(w) > 1}


def fill_contacts(df):
    """Borrow a missing phone, website or email from another listing for the same organization: same address and
    same first word of the name, or exactly the same name. Records where it came from in contact_source."""
    df = df.copy()
    df["contact_source"] = None
    # the first word that names the organization: not a place or kind-of-place word ('West Hill Community Food Bank'
    # and 'West Hill Apartments' at the same address are different organizations)
    first = df["name"].map(lambda n: " ".join([w[:4] for w in ent_words(n) if w not in ENTITY_STOP and w[:4] not in PLACE
                                                and len(w) > 2][:2]))
    same_place = (df["street_key"].fillna("") + "|" + first).where(first != "")
    same_name = df["name"].fillna("").str.lower().str.replace(r"[^a-z0-9]+", " ", regex=True).str.strip()
    n = 0
    for field in ("phone", "website", "email"):
        have = df[field].notna() & (df[field].astype(str).str.strip() != "")
        for strict, key in ((False, same_place.where(df["street_key"].notna())), (True, same_name.where(same_name.str.len() > 6))):
            grp = df[have & key.notna()].groupby(key[have & key.notna()])[field]
            # by name alone, borrow only when every listing with that name agrees (an organization-wide line, not a branch's)
            lookup = grp.agg(lambda v: v.iloc[0] if v.nunique() == 1 else None).dropna() if strict else grp.first()
            missing = ~have & key.notna() & key.isin(lookup.index)
            df.loc[missing, field] = key[missing].map(lookup)
            df.loc[missing, "contact_source"] = "matched from another listing for the same organization"
            n += int(missing.sum())
            have = df[field].notna() & (df[field].astype(str).str.strip() != "")
    return df, n


ENTITY_STOP = STOP | {"and", "for", "at", "de", "du", "la", "le", "des", "program", "programs", "inc", "incorporated", "ltd"}
# words that don't make a listing a different service: places and offices, and words for a kind of organization
PLACE = {"scar", "nort", "york", "etob", "east", "west", "sout", "down", "midt", "miss", "bram", "mark", "rich", "vaug",
         "ajax", "pick", "osha", "onta", "cana", "gta", "offi", "loca", "site", "bran", "main", "head"}
TYPE = {"empl", "coun", "serv", "cent", "agen", "orga", "asso", "soci", "foun", "clin", "heal", "lega", "supp", "reso", "hub"}
SHARED_DOMAINS = {"toronto.ca", "ontario.ca", "canada.ca", "gc.ca", "google.com", "facebook.com", "instagram.com", "linktr.ee",
                  "eventbrite.ca", "eventbrite.com", "navigi.ca", "wordpress.com", "wixsite.com", "blogspot.com", "sites.google.com",
                  "linkedin.com", "twitter.com", "x.com", "tdsb.on.ca", "tcdsb.org", "211ontario.ca", "211toronto.ca", "gov.on.ca"}
# how much a source is trusted to describe a place (contacts, hours, the name to show)
SOURCE_RANK = {"navigi_on": 1, "edu_odef": 0, "health_odhf": 0, "on_settlement_agencies": 0, "on_es_providers_2019": 0,
               "ind_tor_orgs": 0, "on_salc": 0, "opp_triec": 0, "food_nyh_agencies": 0}


def ent_words(name):
    n = re.sub(r"\(.*?\)", " ", str(name or "").lower()).replace("&", " and ")
    return [w for w in re.findall(r"[a-z0-9]+", n)]


def ent_stems(name):
    return {w[:4] for w in ent_words(name) if w not in ENTITY_STOP and len(w) > 1}


def initials(name):
    return "".join(w[0] for w in ent_words(name) if w not in ("and", "of", "the", "for", "de", "la", "du", "des", "at"))


def tail_stems(name):
    """the part after the last ' - ' names a program ('X - Infant Program'), unless it is a place ('X - Scarborough')"""
    parts = str(name or "").split(" - ")
    return ent_stems(parts[-1]) - PLACE if len(parts) > 1 else set()


def same_entity(a, b):
    """True when two names at one address are the same organization or place, not two programs:
    'ACCES' = 'Accessible Community Counselling & Employment Services'; 'Acces Employment Services - Toronto' = either;
    'ACCESS Scarborough - Bridging Program' and 'EYES - Infant Program' are programs (the extra words name one)."""
    ta, tb = ent_stems(a), ent_stems(b)
    if not ta or not tb:
        return False
    if ta == tb:
        return True
    if (ta ^ tb) & (tail_stems(a) | tail_stems(b)):
        return False
    small, big = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
    if small <= big and (big - small) <= PLACE | TYPE:
        return True
    if len(ta & tb) / len(ta | tb) >= 0.75:
        return True
    for x, y in ((a, b), (b, a)):  # an acronym standing alone: 'ACCES', 'CAMH', 'KBCLS'
        core = [w for w in ent_words(x) if w not in ENTITY_STOP and w[:4] not in PLACE and w not in ("services", "service", "centre", "center")]
        if len(core) == 1 and len(core[0]) >= 3 and initials(y).startswith(core[0]):
            return True
    return False


def reg_domain(url):
    d = re.sub(r"^https?://", "", str(url or "").lower()).split("/")[0].removeprefix("www.")
    return d if "." in d else ""


def phone10(p):
    d = re.sub(r"\D", "", str(p or "").split("ext")[0].split("x")[0])
    d = d[1:] if len(d) == 11 and d.startswith("1") else d
    return d if len(d) == 10 else ""


def present(v):
    if v is None:
        return False
    if isinstance(v, float):
        return v == v
    return filled(v) if isinstance(v, str) else True


GENERIC_FIRST = {"canadian", "ontario", "city", "st", "saint", "north", "east", "west", "south", "family", "families", "youth",
                 "women", "womens", "men", "mens", "child", "children", "new", "first", "health", "public", "free", "school",
                 "national", "international", "african", "black", "chinese", "native", "indigenous", "seniors", "west"}


def quality(r):
    f = lambda k: present(r.get(k))
    return (SOURCE_RANK.get(r["source_id"], 2) * 3 + 3 * f("hours") * (r.get("hours_source") == "source") + f("hours")
            + f("phone") + f("website") + f("description") + f("email") + f("eligibility") + (r.get("latitude") is not None))


HISTORY_FIELDS = ("name", "address", "phone", "email", "website", "hours", "description", "application", "eligibility",
                  "record_current")


def history_key(name, skey, website, phone=None, city=None):
    """the same place across rebuilds (row numbers change each time): its name and address, or without an address,
    its name, website, phone and town (several offices of one agency often share a name and have no address)"""
    nm = re.sub(r"[^a-z0-9]+", " ", str(name or "").lower()).strip()
    if filled(skey):
        return f"{nm}|{skey}"
    town = str(city).strip().lower() if filled(city) else ""
    return f"{nm}|{reg_domain(website) if filled(website) else ''}|{phone10(phone) or ''}|{town}"


def record_history(con, df):
    """compare each listing with the last build and keep what changed (listing_history) and when it was first and
    last seen (listing_seen). These tables are never replaced, so the history grows across rebuilds."""
    today = pd.Timestamp.now().strftime("%Y-%m-%d")
    con.execute("CREATE TABLE IF NOT EXISTS listing_history(key TEXT, field TEXT, old TEXT, new TEXT, changed_on TEXT, "
                "source TEXT)")
    con.execute("CREATE INDEX IF NOT EXISTS listing_history_key ON listing_history(key)")
    con.execute("CREATE TABLE IF NOT EXISTS listing_seen(key TEXT PRIMARY KEY, first_seen TEXT, last_seen TEXT)")
    live = df[df.is_duplicate.fillna(0) == 0]
    df["history_key"] = None
    keys = [history_key(n, s, w, p, c) for n, s, w, p, c in zip(live.name, live.street_key, live.website, live.phone, live.city)]
    seen = {}
    for j, k in enumerate(keys):  # true twins (same name, place and phone): number them in a fixed order
        seen[k] = seen.get(k, 0) + 1
        if seen[k] > 1:
            keys[j] = f"{k}#{seen[k]}"
    df.loc[live.index, "history_key"] = keys
    prev = {}
    if has(con, "services"):
        cols = {r[1] for r in con.execute("pragma table_info(services)")}
        if "history_key" in cols:
            sel = ", ".join(f for f in HISTORY_FIELDS if f in cols)
            for row in con.execute(f"select history_key, {sel} from services where coalesce(is_duplicate,0)=0 "
                                   "and history_key is not null"):
                prev[row[0]] = dict(zip([f for f in HISTORY_FIELDS if f in cols], row[1:]))
    src_col = {"hours": "hours_source", "description": "description_source", "application": "application_source"}
    norm = lambda v: None if not filled(str(v) if v is not None else None) or str(v) in ("nan", "None") else str(v).strip()
    changes = []
    if prev:  # the first build with history only takes the starting point
        for i in live.index:
            k = df.at[i, "history_key"]
            old = prev.get(k)
            if old is None:
                changes.append((k, "listing", None, "added", today, df.at[i, "source_id"]))
                continue
            for f in HISTORY_FIELDS:
                a, b = norm(old.get(f)), norm(df.at[i, f] if f in df else None)
                if f == "record_current":
                    a, b = (str(int(float(a))) if a else None), (str(int(float(b))) if b else None)
                if a != b:
                    src = df.at[i, src_col[f]] if f in src_col and src_col[f] in df else df.at[i, "source_id"]
                    changes.append((k, f, a, b, today, None if src is None else str(src)))
        gone = set(prev) - set(df.loc[live.index, "history_key"])
        changes += [(k, "listing", None, "removed", today, None) for k in gone]
    con.executemany("INSERT INTO listing_history VALUES(?,?,?,?,?,?)", changes)
    con.executemany("INSERT INTO listing_seen VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET last_seen=excluded.last_seen",
                    [(k, today, today) for k in df.loc[live.index, "history_key"]])
    con.commit()
    print(f"history: {len(changes)} changes recorded" + ("" if prev else " (first build with history: starting point only)"))
    return df


def _hours_sig(h):
    """the weekly times a piece of hours text means, so 'Mon-Fri 9-5' and 'Monday to Friday 9am-5pm' compare equal"""
    try:
        from hours import parse_hours
    except ImportError:
        sys.path.insert(0, str(ROOT / "portal"))
        from hours import parse_hours
    p = parse_hours(h)
    return json.dumps(p["week"], sort_keys=True) if p["kind"] in ("weekly", "always") else None


def source_conflicts(group, kept):
    """where the sources merged into one listing disagree (phone, website, email, hours): which source said what,
    and which value the listing shows. JSON text, or None when they agree."""
    alias = {"torontopubliclibrary.ca": "tpl.ca"}
    directory = re.compile(r"(?:^|\.)(?:211central\.ca|211toronto\.ca|navigi\.ca|toronto\.ca|ontario\.ca|canada\.ca|google\.|"
                           r"facebook\.com|instagram\.com|linktr\.ee)")
    site = lambda v: (lambda d: None if not d or directory.search(d) else alias.get(d, d))(reg_domain(v))
    norm = {"phone": lambda v: re.sub(r"\D", "", str(v))[-10:] or None,
            "website": site,  # the agency's own domain; links to directories and portals are not a disagreement
            "email": lambda v: str(v).strip().lower() or None,
            "hours": _hours_sig}
    out = []
    for field, f in norm.items():
        seen = {}
        for r in group:
            v = r.get(field)
            if not filled(v):
                continue
            key = f(v)
            if key is None:
                continue
            e = seen.setdefault(key, {"value": str(v), "sources": []})
            if r["source_id"] not in e["sources"]:
                e["sources"].append(r["source_id"])
        if len(seen) > 1:
            shown = f(kept.get(field)) if filled(kept.get(field)) else None
            out.append({"field": field, "shown": shown, "values": list(seen.values())})
    return json.dumps(out) if out else None


# How to get help, from the City's and Toronto Public Library's own pages (checked 2026-12-08):
# tpl.ca/help/your-library-card/identification, toronto.ca child care fee subsidy, toronto.ca rent-geared-to-income
# housing, toronto.ca EarlyON Child and Family Centres.
TPL_CARD = ("A library card is free if you live, work, go to school or own property in Toronto. Bring ID with your name and "
            "address to any branch (a driver's licence or Ontario Photo ID card is enough on its own). Without a permanent "
            "address, one ID with your name, or a letter from a shelter or agency, will do.")
TPL_FEATURES = [("kidsstop", "a KidsStop early literacy centre"), ("leadingreading", "Leading to Reading for children"),
                ("youthhub", "a Youth Hub"), ("teencouncil", "a teen council"), ("clc", "a computer learning centre"),
                ("dih", "a Digital Innovation Hub"), ("adultliteracyprogram", "an adult literacy program"),
                ("publicwashroom", "a public washroom")]
CHILD_CARE_HOW = "Phone or visit the centre to see if it suits your family and to ask about its waitlist."
CHILD_CARE_SUBSIDY = ("For help paying, apply for a City of Toronto child care fee subsidy online (toronto.ca/childcaresubsidy) "
                      "or call 416-338-8888. There is a waitlist, so apply early. If you receive Ontario Works, ask your caseworker.")
CHILD_CARE_AGES = [("igspace", "infant"), ("tgspace", "toddler"), ("pgspace", "preschool"), ("kgspace", "kindergarten"),
                   ("sgspace", "school-age")]
RGI_HOW = ("Apply for rent-geared-to-income housing online through MyAccesstoHousingTO. If you are eligible, you go on the "
           "City's Centralized Waiting List; waits can be long. Help: Access to Housing Resource Centre, 176 Elm Street, "
           "or call 416-338-8888.")
EARLYON_WHO = "Parents and caregivers with children from birth to 6 years"


def plural_list(items):
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


# organizations run by and for First Nations, Inuit and Métis people whose names do not say so
INDIGENOUS_LED = re.compile(r"(?i)anishnawbe|na-me-res|nishnawbe|wigwamen|miziwe biik|council fire|enagb|anduhyaun|"
                            r"gabriel dumont|tungasuvvingat|dodem kanonhsa|seventh generation midwives|thunder woman|"
                            r"native (?:canadian|child|women|men|learning|earth)|aboriginal|indigenous|first nations|m[eé]tis|inuit|two-spirit")


def tag_indigenous(df):
    hit = df.name.fillna("").str.contains(INDIGENOUS_LED) & (df.need != "indigenous")
    df.loc[hit, "also_needs"] = df.loc[hit, "also_needs"].fillna("").map(lambda a: a if "indigenous," in a else a + "indigenous,")
    return int(hit.sum())


def hours_rank(r):
    """how far a record's hours can be trusted: 3 recent published hours, 2 read off the organization's website by
    a person, 1 pattern-matched off a website or OpenStreetMap, 0 published hours more than two years old"""
    src = r.get("hours_source") or "source"
    if src == "source":
        m = re.search(r"(?:19|20)\d\d", str(r.get("last_updated") or ""))  # '2020-12-15' or '23/04/2018'
        return 3 if not m or int(m.group()) >= dt.date.today().year - 2 else 0
    return 2 if src.startswith("agency website (read") else 1


def dedupe(df):
    """Find the same organization or place listed more than once, by any source, and merge it into one listing.

    1. Same street address + same organization by name (word stems, acronyms, place words ignored) -> one listing;
       the best-described record is kept and filled in from the others (hours, phone, email, description...).
    2. Exact repeats without an address (same name, website and phone) -> one listing.
    3. Each remaining listing gets a location_id: the organization's main listing at that address, so its other
       programs there (same website, phone or leading name word) show on one card instead of as separate places.
    Records merged away get is_duplicate=1 and dup_group = the kept record's index."""
    df = df.copy()
    df["hours_updated"] = None  # when merged hours come from another source than the kept record
    df["street_key"] = df.address.map(street_key)
    df["dup_group"] = df.index
    recs = df.to_dict("index")
    parent = {i: i for i in df.index}

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(i, j):
        a, b = find(i), find(j)
        if a != b:
            parent[b] = a

    by_key = df[df.street_key.notna()].groupby("street_key").groups
    for key, ids in by_key.items():
        ids = list(ids)
        for x, i in enumerate(ids):
            for j in ids[x + 1:]:
                if find(i) != find(j) and same_entity(recs[i]["name"], recs[j]["name"]):
                    union(i, j)
    noaddr = df[df.street_key.isna()]
    k = (noaddr.name.fillna("").str.lower().str.replace(r"[^a-z0-9]+", " ", regex=True).str.strip() + "|" +
         noaddr.website.map(reg_domain) + "|" + noaddr.phone.map(phone10) + "|" + noaddr.city.fillna("").str.lower())
    for _, ids in noaddr.groupby(k).groups.items():
        ids = list(ids)
        for j in ids[1:]:
            union(ids[0], j)

    clusters = {}
    for i in df.index:
        clusters.setdefault(find(i), []).append(i)
    fill = ["phone", "website", "email", "description", "application", "languages", "cost", "postal_code", "latitude",
            "longitude", "geo_source", "city"]
    merged = 0
    for members in clusters.values():
        if len(members) < 2:
            continue
        rs = sorted(members, key=lambda i: -quality(recs[i]))
        keep, rest = rs[0], rs[1:]
        k = dict(recs[keep])
        for f in fill:
            if not present(k.get(f)):
                v = next((recs[i].get(f) for i in rest if present(recs[i].get(f))), None)
                if v is not None:
                    k[f] = v
                    if f == "latitude":
                        k["longitude"] = next(recs[i]["longitude"] for i in rest if present(recs[i].get("latitude")))
        # hours: recent published hours first, then hours read off the organization's own website (by a person,
        # then by pattern), and published hours from an old list (2020's children's mental health list) only last;
        # among equals, the most recently updated source
        hrs = [recs[i] for i in rs if filled(recs[i].get("hours"))]
        if hrs:
            best = max(hrs, key=lambda r: (hours_rank(r), str(r.get("last_updated") or "")))
            k["hours"], k["hours_source"] = best["hours"], best.get("hours_source")
            k["hours_updated"] = best.get("last_updated") if (best.get("hours_source") or "source") == "source" else None
            same = {re.sub(r"\W+", " ", str(recs[i]["name"]).lower()).strip() for i in rs}
            sessions = list(dict.fromkeys(r["hours"].strip() for r in hrs if r["source_id"] == best["source_id"]))
            if len(same) == 1 and len(sessions) > 1:  # one program listed once per session: keep every session's times
                k["hours"] = "; ".join(sessions)
        elig = [recs[i]["eligibility"] for i in rs if filled(recs[i].get("eligibility"))]
        if elig:
            k["eligibility"] = max(elig, key=len)
        # what a source published first, then what a person read on the organization's site, then text picked off a
        # page automatically ('Hours & Information This location is closed...'); the longest among equals
        drank = lambda s: 0 if "auto" in str(s or "") else 1 if str(s or "").startswith("agency website") else 2
        desc = [recs[i] for i in rs if filled(recs[i].get("description"))]
        if desc:
            best = max(desc, key=lambda r: (drank(r.get("description_source")), len(r["description"])))
            k["description"], k["description_source"] = best["description"], best.get("description_source")
        # the type of help most sources agree on (trusted sources count double); the rest become "also"
        votes = {}
        for i in rs:
            votes[recs[i]["need"]] = votes.get(recs[i]["need"], 0) + (1 + (SOURCE_RANK.get(recs[i]["source_id"], 2) >= 2))
        k["need"] = max(votes, key=lambda n: (votes[n], n == recs[keep]["need"]))
        also = set()
        for i in rs:
            also |= {x for x in str(recs[i].get("also_needs") or "").split(",") if x} | {recs[i]["need"]}
        also.discard(k["need"])
        k["also_needs"] = "".join(f"{x}," for x in sorted(also))
        # topics: navigi's organization-wide lists add every program's category; use them only if nothing better
        tag_lists = [recs[i]["tags"] for i in rs if filled(recs[i].get("tags"))]
        good = [t for t in tag_lists if len(t.split(";")) <= 6] or tag_lists
        tags = []
        for t in good:
            tags += [x.strip() for x in t.split(";") if x.strip() and x.strip() not in tags]
        k["tags"] = "; ".join(tags[:8]) or None
        # the name to show: a readable one (not an all-caps acronym, not "X - Service at X - Place")
        names = [recs[i]["name"] for i in rs if filled(recs[i].get("name"))]
        nice = [n for n in names if " at " not in n and not re.fullmatch(r"[A-Z0-9&'. -]+", n) and len(n.split()) >= 2
                and not re.match(r"[A-Z]{2,7}\s+-", n)]  # not 'BYH - Services' (but 'ACCES Employment' is a brand: keep)
        if nice:  # the shortest readable name: 'Acces Employment Services', not 'Accessible Community Counselling and ...'
            k["name"] = min(nice, key=lambda n: (len(re.sub(r"\s*(?:-\s*Toronto|\(Toronto\))\s*$", "", n)), n))
        k["name"] = re.sub(r"\s*(?:-\s*Toronto|\(Toronto\))\s*$", "", k["name"] or "") or k["name"]
        # current if any source is current; a source that doesn't mark old records (None) counts as current
        cur = [recs[i].get("record_current") if present(recs[i].get("record_current")) else 1 for i in rs]
        k["record_current"] = max(cur)
        k["last_updated"] = max((str(recs[i]["last_updated"]) for i in rs if filled(str(recs[i].get("last_updated") or ""))), default=k.get("last_updated"))
        k["is_toronto"] = max(int(recs[i].get("is_toronto") or 0) for i in rs)
        k["merged_sources"] = ",".join(dict.fromkeys(recs[i]["source_id"] for i in rs))
        k["conflicts"] = source_conflicts([recs[i] for i in rs], k)
        recs[keep] = k
        for i in rest:
            recs[i]["dup_group"] = keep
            merged += 1
    out = pd.DataFrame.from_dict(recs, orient="index")
    out["is_duplicate"] = (out.dup_group != out.index).astype(int)

    # 3. one card per organization per address: link a place's programs to the organization's main listing there
    live = out[(out.is_duplicate == 0) & out.street_key.notna()]
    doms = live.website.map(reg_domain)
    phones = live.phone.map(phone10)
    firsts = live.name.map(lambda n: next((w for w in ent_words(n) if w not in ENTITY_STOP), ""))
    # a domain or phone used by many different organizations (a shared building line, a platform) proves nothing
    shared_d = {d for d, g in firsts.groupby(doms) if d and g.nunique() > 6} | SHARED_DOMAINS
    shared_p = {p for p, g in firsts.groupby(phones) if p and g.nunique() > 3}
    out["location_id"] = out.index
    for key, ids in live.groupby("street_key").groups.items():
        ids = list(ids)
        if len(ids) < 2:
            continue
        par = {i: i for i in ids}

        def f2(i):
            while par[i] != i:
                i = par[i]
            return i
        for x, i in enumerate(ids):
            for j in ids[x + 1:]:
                d, p = doms[i], phones[i]
                link = ((d and d == doms[j] and d not in shared_d) or (p and p == phones[j] and p not in shared_p) or
                        (len(firsts[i]) >= 3 and firsts[i] == firsts[j] and firsts[i] not in GENERIC_FIRST
                         and out.at[i, "source_id"] == out.at[j, "source_id"]) or
                        same_entity(str(out.at[i, "program"] or ""), out.at[j, "name"]) or same_entity(str(out.at[j, "program"] or ""), out.at[i, "name"]))
                if link:
                    par[f2(j)] = f2(i)
        groups = {}
        for i in ids:
            groups.setdefault(f2(i), []).append(i)
        for g in groups.values():
            if len(g) < 2:
                continue
            # the main listing: from a source that lists places (not programs), best described, shortest name
            main = min(g, key=lambda i: (out.at[i, "source_id"] == "navigi_on" and filled(out.at[i, "program"]) and not
                                         same_entity(str(out.at[i, "program"]), out.at[i, "name"]),
                                         -quality(out.loc[i].to_dict()), len(str(out.at[i, "name"]))))
            out.loc[g, "location_id"] = main
    # merged copies point at the same place as the listing they were merged into
    dup = out.is_duplicate == 1
    out.loc[dup, "location_id"] = out.loc[out.loc[dup, "dup_group"], "location_id"].values
    print(f"merged {merged} repeat listings; {int(((out.is_duplicate == 0) & (out.location_id != out.index)).sum())} programs "
          f"attached to {out[(out.is_duplicate == 0) & (out.location_id != out.index)].location_id.nunique()} places")
    return out


# ---- dead websites: archive / flag, applied on every run so archived listings never come back --------------

WEBSITE_DEPENDENT = {"navigi_on", "on_settlement_agencies", "on_es_providers_2019", "on_cymh", "dis_odsp_es",
                     "ind_tor_orgs", "food_feedontario", "legal_cleo_toronto", "on_physio", "tor_211_legacy"}


def apply_suppressions(con, df):
    """Remove listings whose website is on the suppression list (website-dependent sources) or that were
    suppressed by hand; flag the rest. Archived rows go to `services_archived` with the reason."""
    # broken links replaced by hand with the organization's own site, or removed (data/curated/link_fixes.jsonl)
    fixes_path = ROOT / "data" / "curated" / "link_fixes.jsonl"
    rows = [json.loads(x) for x in fixes_path.read_text(encoding="utf-8").splitlines() if x.strip()] if fixes_path.exists() else []
    n = 0
    plain = lambda s: re.sub(r"[^a-z0-9]", "", str(s or "").lower())  # names are tidied later: compare letters and digits
    pname, paddr = df.name.map(plain), df.address.map(plain)
    for x in rows:  # 'name' limits a fix to one listing when the same link is right for others
        if not x.get("old"):
            continue
        hit = df.website == x["old"]
        if x.get("name"):
            hit &= pname == plain(x["name"])
        df.loc[hit, "website"] = x["new"]
        n += int(hit.sum())
    # a 211 record page is not the organization's website, and this directory does not use 211 (Daily Bread's
    # list links many food banks to one); the link is dropped, and the listing keeps everything else
    rec211 = df.website.fillna("").str.contains(r"(?i)^https?://(?:[a-z0-9-]+\.)*(?:211[a-z]*|search211)\.ca/[^?#\s]+")
    df.loc[rec211, "website"] = None
    print(f"links to 211 record pages dropped: {int(rec211.sum())}")
    # the organization's own site added by hand to a listing that has none ('old' empty; 'name', and 'address'
    # when the same name is used at several places), after checking the site names the organization
    for x in rows:
        if x.get("old") or not x.get("name"):
            continue
        hit = (pname == plain(x["name"])) & df.website.map(lambda w: not filled(w))
        if x.get("address"):
            hit &= paddr == plain(x["address"])
        df.loc[hit, "website"] = x["new"]
        n += int(hit.sum())
    print(f"links fixed or added by hand: {n}")
    df["website_status"] = None
    if has(con, "link_status"):
        st = dict(con.execute("select website, status from link_status").fetchall())
        df["website_status"] = df.website.map(st)
    if not has(con, "suppressions"):
        return df, pd.DataFrame()
    sup = pd.read_sql_query("select * from suppressions", con)
    dead_sites = dict(zip(sup[sup.match_type == "website"].match_value, sup[sup.match_type == "website"].evidence))
    names = set(sup[sup.match_type == "record"].match_value)
    retired = dict(zip(sup[sup.match_type == "source"].match_value, sup[sup.match_type == "source"].reason))
    df["record_key"] = df.source_id + "|" + df.name.fillna("").str.lower().str.strip() + "|" + df.address.fillna("").str.lower().str.strip()
    # Navigi marks some sites dead itself
    nav_dead = set()
    if has(con, "raw_navigi_on"):
        nav_dead = {w for (w,) in con.execute("select website from raw_navigi_on where website_dead in ('True','1')") if w}
    site_dead = df.website.isin(dead_sites.keys()) | df.website.isin(nav_dead)
    archive = (site_dead & df.source_id.isin(WEBSITE_DEPENDENT)) | df.record_key.isin(names) | df.source_id.isin(retired.keys())
    df.loc[site_dead & ~archive, "website_status"] = "website broken (listing kept: current official source)"
    arch = df[archive].copy()
    arch["archive_reason"] = arch.apply(lambda r: f"source retired: {retired[r.source_id]}" if r.source_id in retired else
                                        "suppressed by hand" if r.record_key in names else
                                        f"website dead: {dead_sites.get(r.website) or 'flagged dead by Navigi'}", axis=1)
    arch["archived_on_run"] = dt.datetime.now().isoformat(timespec="seconds")
    return df[~archive].copy(), arch


NAME_NEED = [(r"dementia|long.term care|care home|nursing home|hospice|hospital|clinic|health|medical|dental|pharmacy", "health"),
             (r"\bdeaf|\bblind|disabilit|autism|accessib", "disability"),
             (r"food bank|meal|pantry|kitchen", "food"), (r"shelter|housing|hostel|residence", "housing_shelter"),
             (r"legal|law\b|tenant", "legal"), (r"newcomer|immigra|settlement|refugee", "settlement_newcomer"),
             (r"employment|career|\bjobs?\b", "employment"), (r"child ?care|daycare|parent|early ?on|nursery", "child_family"),
             (r"counsell|mental|addiction|crisis|distress", "mental_health_addictions"),
             (r"school|college|universit|literacy|tutor|learning", "education_training")]


REC_KIND = {"crc": ("community_hub", "Community recreation centre"),
            "school": ("education_training", "School (City recreation programs are held here)"),
            "church": ("community_hub", "Church hall (City recreation programs are held here)"),
            "camp": ("community_hub", "City camp site")}
SHELTER_SECTOR = {"Mixed Adult": "adults of any gender", "Men": "men", "Women": "women", "Youth": "youth (16 to 24)",
                  "Families": "families with children"}


def shelter_who(sector, model, service_type):
    who = SHELTER_SECTOR.get(str(sector), str(sector).lower() if filled(sector) else "")
    kind = {"Emergency": "Emergency shelter", "Transitional": "Transitional housing program"}.get(str(model), "Shelter")
    plain = {"Motel/Hotel Shelter": "in a hotel", "Top Bunk Contingency Space": "overflow space",
             "Alternative Space Protocol": "overflow space", "Temporary contingency spaces": "overflow space",
             "Surge site": "overflow space", "Warming Centre": "warming centre", "24-Hour Respite Site": "24-hour respite site",
             "24-Hour Women's Drop-in": "24-hour drop-in", "Isolation/Recovery Site": "recovery site"}
    extra = f" ({plain.get(str(service_type), str(service_type).lower())})" if filled(service_type) and str(service_type) != "Shelter" else ""
    return f"{kind}{extra} for {who}" if who else kind + extra


def child_care_programs(opt):
    if not filled(opt):
        return None
    parts = [re.sub(r"\(.*?\)", "", x).strip().lower() for x in str(opt).split(",")]
    parts = [x for x in parts if x]
    return ("Offers " + ", ".join(parts) + " care") if parts else None


NAVIGI_CAT = {"education-training": "Education and training", "mental-health-addictions": "Mental health and addictions",
              "information-referrals-navigation": "Information and referral", "health-care-medical": "Health care",
              "advocacy-care-coordination": "Advocacy and support", "childcare-parenting": "Child care and parenting",
              "wellness-recreation": "Wellness and recreation", "emergency-crisis": "Crisis support",
              "culture-spirituality": "Culture and spirituality", "housing-homelessness": "Housing and homelessness",
              "income-financials": "Money and benefits", "food-nutrition": "Food", "employment-work": "Employment",
              "justice-legal": "Legal help", "mobility-accessibility": "Accessibility", "hygiene-personal-care": "Hygiene",
              "other-services": "Other services", "environment-nature": "Environment", "language-translation": "Language and translation",
              "goods-clothing": "Clothing and goods", "technology-communication": "Technology", "transportation": "Transportation",
              "pets-animals": "Pets"}


NAVIGI_STAGE = {"INFANCY": "babies", "EARLY_CHILDHOOD": "young children", "CHILDHOOD": "children", "YOUTH": "youth",
                "ADULTHOOD": "adults", "OLDER_ADULTHOOD": "older adults", "SENIORS": "seniors"}
STAGE_ORDER = list(NAVIGI_STAGE.values())


def plain_list(words):
    words = list(dict.fromkeys(words))
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1]


def navigi_who(who):
    """{"LIFE_STAGE": ["ADULTHOOD", "YOUTH"], "POPULATION_FOCUS": ["NEWCOMERS"]} -> 'For youth and adults; newcomers'"""
    try:
        d = json.loads(who) if isinstance(who, str) else who
    except ValueError:
        return None
    if not isinstance(d, dict):
        return None
    stages = [NAVIGI_STAGE.get(x, x.replace("_", " ").lower()) for x in d.get("LIFE_STAGE") or []]
    focus = [x.replace("_", " ").lower() for x in d.get("POPULATION_FOCUS") or [] if x not in (d.get("LIFE_STAGE") or [])]
    parts = []
    if stages and len(set(stages)) < 4:
        parts.append("For " + plain_list(sorted(set(stages), key=lambda x: (STAGE_ORDER.index(x) if x in STAGE_ORDER else 99, x))))
    if focus:
        parts.append("Especially for " + plain_list(sorted(set(focus))))
    return ". ".join(parts) or None


def navigi_tags(cats):
    if not filled(cats):
        return None
    return "; ".join(NAVIGI_CAT.get(c.strip(), c.strip().replace("-", " ").capitalize()) for c in str(cats).split(";") if c.strip())


EO_WHO = {"general jobseeker support": "people looking for work", "disability jobseeker support": "job seekers with disabilities",
          "youth jobseeker support": "youth looking for work", "employer support": "employers looking to hire",
          "apprenticeship": "people interested in apprenticeships", "literacy and basic skills": "adults improving reading, writing and math"}


def eo_who(types):
    """Employment Ontario service types -> who it's for, in plain words."""
    if not filled(types):
        return None
    who = [EO_WHO.get(t.strip().lower(), t.strip()) for t in re.split(r";|,", str(types)) if t.strip()]
    return ("For " + plain_list(list(dict.fromkeys(who)))) if who else None


def cymh_topics(terms):
    """'Income Support and Employment - Employment - Job Finding Assistance - Job Search Resource Centres' -> 'Job search resource centres'"""
    if not filled(terms):
        return None
    out = []
    for t in str(terms).split(";"):
        leaf = re.sub(r"\s*\*.*$", "", t).split(" - ")[-1].strip()
        if leaf and len(leaf) < 60:
            leaf = leaf[0].upper() + leaf[1:].lower()
            if leaf not in out:
                out.append(leaf)
    return "; ".join(out[:5]) or None


def cymh_name(name):
    """'Agency - Employment Services at Agency - North York' -> 'Agency (North York)';
    'Agency - Strengthening Families at Agency - Toronto' -> 'Agency - Strengthening Families'"""
    m = re.fullmatch(r"(.+?) - (.+?) at (.+?) - (.+)", str(name or "").strip())
    if not m:
        return name
    agency, service, place = (x.strip() for x in (m.group(1), m.group(2), m.group(4)))
    generic = ent_stems(service) <= (PLACE | TYPE | ent_stems(agency))
    return f"{agency} ({place})" if generic else f"{agency} - {service}"


def _polys(con, table):
    """(name, bbox, rings) for each boundary in a City GeoJSON table"""
    out = []
    for name, geom in con.execute(f"select area_name, geometry from {table}"):
        g = json.loads(geom)
        polys = g["coordinates"] if g["type"] == "MultiPolygon" else [g["coordinates"]]
        rings = [p[0] for p in polys]
        xs = [x for r in rings for x, _ in r]
        ys = [y for r in rings for _, y in r]
        out.append((re.sub(r"\s*\(\d+\)$", "", name), (min(xs), max(xs), min(ys), max(ys)), rings))
    return out


def _inside(x, y, ring):
    hit, j = False, len(ring) - 1
    for i in range(len(ring)):
        xi, yi = ring[i]
        xj, yj = ring[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / ((yj - yi) or 1e-12) + xi:
            hit = not hit
        j = i
    return hit


def _which(polys, lat, lon):
    for name, (x0, x1, y0, y1), rings in polys:
        if x0 <= lon <= x1 and y0 <= lat <= y1 and any(_inside(lon, lat, r) for r in rings):
            return name
    return None


def place_context(con, df):
    """neighbourhood and ward (City boundaries) and the nearest TTC subway station and stop, for places with a map point"""
    for c in ("neighbourhood", "ward", "near_station", "near_stop"):
        df[c] = None
    pts = df.latitude.notna() & df.longitude.notna() & df.latitude.between(43.55, 43.9) & df.longitude.between(-79.7, -79.1)
    if not pts.any():
        return df
    hoods = _polys(con, "raw_tor_neighbourhoods") if has(con, "raw_tor_neighbourhoods") else []
    wards = _polys(con, "raw_tor_wards") if has(con, "raw_tor_wards") else []
    stops = q(con, "select stop_name, stop_lat, stop_lon, kinds, routes from raw_ttc_stops") if has(con, "raw_ttc_stops") else None
    if stops is not None:
        stops["lat"], stops["lon"] = stops.stop_lat.astype(float), stops.stop_lon.astype(float)
        sub = stops[stops.kinds.str.contains("subway")].copy()
        sub["station"] = sub.stop_name.str.replace(r"\s*-\s*.*$", "", regex=True).str.strip()
        sub = sub.groupby("station")[["lat", "lon"]].mean().reset_index()
        surf = stops[~stops.kinds.str.contains("subway")].reset_index(drop=True)
        cell = {}
        for i, (la, lo) in enumerate(zip(surf.lat, surf.lon)):
            cell.setdefault((round(la * 100), round(lo * 100)), []).append(i)
    import math
    walk = lambda m: max(1, round(m / 80))  # about 80 m a minute
    n_h = n_s = 0
    for i in df.index[pts]:
        lat, lon = float(df.at[i, "latitude"]), float(df.at[i, "longitude"])
        if hoods:
            df.at[i, "neighbourhood"] = _which(hoods, lat, lon)
            n_h += df.at[i, "neighbourhood"] is not None
        if wards:
            df.at[i, "ward"] = _which(wards, lat, lon)
        if stops is None:
            continue
        kx = math.cos(math.radians(lat)) * 111_320
        d = ((sub.lat - lat) * 110_540) ** 2 + ((sub.lon - lon) * kx) ** 2
        j = d.idxmin()
        m = math.sqrt(d[j])
        if m <= 1500:
            df.at[i, "near_station"] = f"{sub.station[j]}|{round(m)}|{walk(m)}"
            n_s += 1
        best = None
        for a in (-1, 0, 1):
            for b in (-1, 0, 1):
                for k in cell.get((round(lat * 100) + a, round(lon * 100) + b), []):
                    mm = math.hypot((surf.lat[k] - lat) * 110_540, (surf.lon[k] - lon) * kx)
                    if best is None or mm < best[0]:
                        best = (mm, k)
        if best and best[0] <= 600:
            k = best[1]
            kinds = "streetcar" if "streetcar" in surf.kinds[k] else "bus"
            df.at[i, "near_stop"] = f"{surf.stop_name[k]}|{round(best[0])}|{walk(best[0])}|{kinds}|{surf.routes[k]}"
    print(f"place context: {n_h} neighbourhoods, {n_s} within 1.5 km of a subway station")
    return df


LANGS = ["Arabic", "Farsi", "Persian", "Dari", "Pashto", "Urdu", "Hindi", "Punjabi", "Gujarati", "Bengali", "Tamil",
         "Sinhala", "Mandarin", "Cantonese", "Chinese", "Korean", "Japanese", "Vietnamese", "Tagalog", "Filipino", "Spanish",
         "Portuguese", "French", "Italian", "Polish", "Russian", "Ukrainian", "Somali", "Amharic", "Tigrinya", "Oromo",
         "Swahili", "Turkish", "Kurdish", "Hungarian", "Greek", "Hebrew", "Yiddish", "Romanian", "Serbian", "Croatian",
         "Bosnian", "Albanian", "Armenian", "Nepali", "Tibetan", "Thai", "Khmer", "Lao", "Burmese", "Malayalam", "Telugu",
         "Kannada", "Marathi", "Haitian Creole", "Twi", "Yoruba", "Igbo", "Hausa", "Lingala", "Kinyarwanda", "Ojibwe",
         "Anishinaabemowin", "Cree", "Oji-Cree", "Mohawk", "Inuktitut", "ASL", "American Sign Language", "LSQ"]
LANG_RX = re.compile(r"\b(" + "|".join(re.escape(x) for x in sorted(LANGS, key=len, reverse=True)) + r")\b")
def earlyon_languages(v, french_program=None):
    """the City's EarlyON language list ('Chinese - Other; Hindi; Tamil'), as a languages field. The list names the
    languages offered besides the program's own, so English (or French, for French programs) comes first."""
    if not filled(v) and not filled(french_program):
        return None
    out = ["French" if filled(french_program) else "English"]
    for x in re.split(r"\s*;\s*", str(v or "")):
        x = re.sub(r"\s*-\s*other$", "", x.strip(), flags=re.I)
        if x and not re.search(r"(?i)program", x) and x.lower() not in (y.lower() for y in out):
            out.append(x)
    return ", ".join(out)


LANG_CONTEXT = re.compile(r"(?i)(?:languages?|speak|spoken|available in|offered in|provided in|services? in|support in|"
                          r"counsell?ing in|staff (?:who )?speak|interpret\w*|multilingual|in your language)[^.;]{0,160}")
LANG_SPEAKING = re.compile(r"\b(" + "|".join(re.escape(x) for x in LANGS) + r")[- ]speaking\b")
COST_RX = [(re.compile(r"(?i)\b(?:free of charge|at no (?:cost|charge)|no (?:cost|fee|charge)s?\b(?! for parking)|"
                       r"(?:services?|programs?|counsell?ing|clinics?|meals?|support|help|it) (?:are|is) (?:all )?free\b|"
                       r"\bfree (?:and confidential|legal|counsell?ing|services?|programs?|meals?|clinics?|support|help|"
                       r"tax|food|groceries|dental|eye|wi-?fi|internet)\b)"), "Free"),
           (re.compile(r"(?i)sliding[- ]scale"), "Sliding scale (based on income)"),
           (re.compile(r"(?i)\bfees? (?:apply|may apply|are charged)|fee[- ]for[- ]service|\bthere is a (?:small )?fee\b"),
            "Fees apply")]
INTAKE_RX = [(re.compile(r"(?i)\bno referral(?:s)? (?:is |are )?(?:needed|required|necessary)|without a referral|"
                         r"self[- ]referrals? (?:are )?(?:welcome|accepted)|you can refer yourself|refer yourself"),
              "No referral needed: you can contact them yourself."),
             (re.compile(r"(?i)\b(?:referral (?:is |from a [a-z ]+ is )?required|requires? a referral|must be referred|"
                         r"by referral only|referrals? from (?:a |your )?(?:doctor|physician|health care provider))"),
              "A referral is needed (for example from a doctor or worker)."),
             (re.compile(r"(?i)\bwalk-ins? (?:are )?welcome|\bwalk-in (?:clinic|service|counsell?ing|hours|basis)|"
                         r"\bdrop in any ?time|\bno appointment (?:is )?(?:needed|necessary|required)"), "Walk in, no appointment needed."),
             (re.compile(r"(?i)\bby appointment(?: only)?\b|\bappointments? (?:are |is )?(?:required|necessary|needed)|"
                         r"\bbook an appointment\b"), "By appointment: call or book first.")]


def text_facts(df):
    """languages, cost and how to get in, read from what the listing's own text already says (description, who it's
    for, program name, the charity's CRA text), for listings that have none of these. Marked as read from the text."""
    df["text_facts"] = None
    text = (df.description.fillna("") + ". " + df.eligibility.fillna("") + ". " + df.program.fillna("") + ". " +
            df.get("charity_programs", pd.Series("", index=df.index)).fillna(""))
    n = {"languages": 0, "cost": 0, "application": 0}
    for i in df.index:
        t = text[i]
        if len(t) < 12:
            continue
        got = []
        if not filled(df.at[i, "languages"]):
            found = []
            for span in LANG_CONTEXT.findall(t):
                found += [m for m in LANG_RX.findall(span)]
            found += LANG_SPEAKING.findall(t)
            found = [("Farsi" if x == "Persian" else "Filipino (Tagalog)" if x in ("Tagalog", "Filipino") else
                      "ASL" if x == "American Sign Language" else x) for x in found]
            found = list(dict.fromkeys(found))
            if found and not (found == ["French"] and not re.search(r"(?i)\bfrench|francophone|en français", t)):
                df.at[i, "languages"] = ", ".join(["English"] + [x for x in found if x != "English"]) \
                    if not re.search(r"(?i)\bonly in\b", t) else ", ".join(found)
                got.append("languages")
        if not filled(df.at[i, "cost"]):
            for rx, label in COST_RX:
                if rx.search(t) and not re.search(r"(?i)toll[- ]free|barrier[- ]free", rx.search(t).group(0)):
                    df.at[i, "cost"] = label
                    got.append("cost")
                    break
        if not filled(df.at[i, "application"]):
            notes = [label for rx, label in INTAKE_RX if rx.search(t)]
            if notes and not ("No referral needed: you can contact them yourself." in notes and
                              "A referral is needed (for example from a doctor or worker)." in notes):
                df.at[i, "application"] = " ".join(dict.fromkeys(notes))
                df.at[i, "application_source"] = "read from the listing's own description (verify)"
                got.append("application")
        for g in got:
            n[g] += 1
        if got:
            df.at[i, "text_facts"] = ",".join(got)
    print("read from listing text: " + ", ".join(f"{k} {v}" for k, v in n.items()))
    return df


def osm_hours_fill(con, df):
    """opening hours from OpenStreetMap for listings that have none: the same place (within 120 m) with a matching name"""
    if not has(con, "raw_osm_hours"):
        return df
    import math
    osm = q(con, "select name, latitude, longitude, opening_hours from raw_osm_hours where opening_hours is not null")
    stop = {"the", "of", "and", "for", "toronto", "centre", "center", "inc", "services", "service", "community", "&"}
    words = lambda n: {w for w in re.findall(r"[a-z0-9']+", str(n or "").lower()) if w not in stop and len(w) > 1}
    cell = {}
    for k, (la, lo) in enumerate(zip(osm.latitude, osm.longitude)):
        cell.setdefault((round(la * 200), round(lo * 200)), []).append(k)
    n = 0
    need = df.hours.map(lambda h: not filled(h)) & df.latitude.notna()
    for i in df.index[need]:
        lat, lon = float(df.at[i, "latitude"]), float(df.at[i, "longitude"])
        mine = words(df.at[i, "name"]) | words(str(df.at[i, "name"]).split(" - ")[0])
        if not mine:
            continue
        kx = math.cos(math.radians(lat)) * 111_320
        best = None
        for a in (-1, 0, 1):
            for b in (-1, 0, 1):
                for k in cell.get((round(lat * 200) + a, round(lon * 200) + b), []):
                    m = math.hypot((osm.latitude[k] - lat) * 110_540, (osm.longitude[k] - lon) * kx)
                    theirs = words(osm.name[k])
                    overlap = len(mine & theirs) / max(1, min(len(mine), len(theirs)))
                    if m <= 120 and theirs and overlap >= 0.6 and (best is None or (overlap, -m) > best[0]):
                        best = ((overlap, -m), k)
        if best:
            df.at[i, "hours"] = osm.opening_hours[best[1]]
            df.at[i, "hours_source"] = "OpenStreetMap (community-mapped, verify)"
            n += 1
    print(f"hours from OpenStreetMap: {n} listings")
    return df


def _sentence_case(s):
    """THE CHARITY'S TEXT IN CAPITALS -> 'The charity's text in capitals', keeping place names and acronyms"""
    s = re.sub(r"\s+", " ", str(s or "")).strip()
    letters = re.sub(r"[^A-Za-z]", "", s)
    if letters and sum(c.isupper() for c in letters) > 0.7 * len(letters):
        s = s.lower()
        s = re.sub(r"(^|[.!?]\s+)([a-z])", lambda m: m.group(1) + m.group(2).upper(), s)
        s = re.sub(r"\b(toronto|ontario|canada|canadian|gta|scarborough|etobicoke|york|peel|durham|halton|i)\b",
                   lambda m: m.group(1).upper() if m.group(1) in ("gta", "i") else m.group(1).title(), s)
    return s


def charity_text(s, org_name=""):
    """sentence case, with the organization's own acronyms and well-known ones in capitals"""
    import tidy as TD
    s = _sentence_case(s)
    words = {"id", "sin", "oas", "gis", "cas", "ei", "ow", "eo", "lamp", "oasis", "cee", "iv", "cpp", "tpl", "cic", "afs"}
    own = set()
    for part in (org_name if isinstance(org_name, (list, tuple)) else [org_name]):  # only from names in mixed case
        part = str(part or "")
        if not TD.shouting(part):
            own |= {w.lower() for w in re.findall(r"\b[A-Z]{2,6}\b", part)}
    caps = (own | TD.ACRONYMS) - words
    return re.sub(r"\b([A-Za-z]{2,6})\b", lambda m: m.group(1).upper() if m.group(1).lower() in caps else m.group(1), s)


def apply_agency_updates(con, df):
    """corrections an organization sent in for its own listing (approved by a person) replace what the sources said.
    The listing is found by its name and street address as they were when the update was sent (ids change per build)."""
    if not has(con, "submitted_programs"):
        return df
    ups = q(con, "select * from submitted_programs where kind='update' order by approved_at")
    if not len(ups):
        return df
    for c in ("hours_source", "description_source", "application_source"):
        if c not in df:
            df[c] = None
    n = 0
    live = df.is_duplicate.fillna(0) == 0 if "is_duplicate" in df else pd.Series(True, index=df.index)
    for r in ups.itertuples():
        hit = live & (df.name.fillna("").str.lower() == str(r.listing_name or "").lower())
        if r.listing_address:
            hit &= df.address.map(lambda a: street_key(a)) == street_key(r.listing_address)
        if not hit.any():
            print(f"agency update {r.ref}: listing '{r.listing_name}' not found")
            continue
        when = str(r.approved_at or "")[:10]
        note = f"confirmed by the organization ({when})"
        for col, val in (("description", r.description), ("application", r.how_to_get_in), ("eligibility", r.who_for),
                         ("hours", r.hours), ("phone", r.phone), ("email", r.email), ("website", r.website),
                         ("cost", r.cost), ("languages", r.languages)):
            if filled(val):
                df.loc[hit, col] = val
                src_col = {"description": "description_source", "application": "application_source", "hours": "hours_source"}.get(col)
                if src_col:
                    df.loc[hit, src_col] = note
        df.loc[hit, "record_current"] = 1
        df.loc[hit, "last_updated"] = when
        n += int(hit.sum())
    print(f"agency updates applied to {n} listings")
    return df


def match_charities(con, df):
    """the registered charity behind a listing (CRA List of charities): by its website, or by its name and postal code.
    Adds the charity's number, category and its own description of its programs."""
    import tidy as TD
    for c in ("charity_bn", "charity_name", "charity_category", "charity_programs", "charity_year"):
        df[c] = None
    if not has(con, "raw_cra_charities"):
        return df
    ch = q(con, "select * from raw_cra_charities")
    generic = {"facebook.com", "instagram.com", "gmail.com", "blogspot.com", "wordpress.com", "google.com", "linkedin.com",
               "canadahelps.org", "wix.com", "wixsite.com", "squarespace.com", "twitter.com", "youtube.com", "linktr.ee"}
    by_dom = {}
    for bn, webs in zip(ch.bn, ch.websites.fillna("")):
        for w in webs.split():
            d = reg_domain(w if "//" in w else "http://" + w)
            if d and d not in generic:
                by_dom.setdefault(d, set()).add(bn)
    key = lambda n: re.sub(r"\b(the|inc|incorporated|corporation|corp|ltd|limited|of|toronto|canada)\b", " ",
                           re.sub(r"[^a-z0-9 ]", " ", str(n or "").lower().replace("&", " and "))).split()
    by_name = {}
    for bn, n1, n2, pc in zip(ch.bn, ch.legal_name, ch.name, ch.postal_code.fillna("")):
        for n in {n1, n2}:
            k = " ".join(key(n))
            if len(k) >= 6:
                by_name.setdefault(k, []).append((bn, pc.replace(" ", "").upper()[:3]))
    info = ch.set_index("bn")
    year = str(ch.fiscal_period_end.dropna().max() or "")[:4]
    hits = 0
    for i in df.index:
        bn = None
        d = reg_domain(df.at[i, "website"]) if filled(df.at[i, "website"]) else None
        if d and d in by_dom and len(by_dom[d]) <= 2:
            cands = sorted(by_dom[d])
            names = " ".join(key(df.at[i, "name"]))
            bn = max(cands, key=lambda b: len(set(key(info.at[b, "name"])) & set(names.split())))
        if not bn:
            org = str(df.at[i, "name"] or "").split(" - ")[0]
            for n in (org, df.at[i, "program"]):
                k = " ".join(key(n))
                if k in by_name:
                    fsa = str(df.at[i, "postal_code"] or "").replace(" ", "").upper()[:3]
                    same = [b for b, p in by_name[k] if fsa and p == fsa] or (by_name[k] if len(by_name[k]) == 1 else [])
                    if same:
                        bn = same[0][0] if isinstance(same[0], tuple) else same[0]
                        break
        if not bn:
            continue
        r = info.loc[bn]
        df.at[i, "charity_bn"] = bn
        df.at[i, "charity_name"] = TD.name_case(r["legal_name"])
        df.at[i, "charity_category"] = r["category"]
        progs = charity_text(r["programs"], [r["name"], r["legal_name"], df.at[i, "name"]]) if filled(r["programs"]) else None
        df.at[i, "charity_programs"] = progs[:1200] if progs else None
        df.at[i, "charity_year"] = year
        hits += 1
        if progs and not filled(df.at[i, "description"]) and len(progs) >= 40:
            short = progs if len(progs) <= 320 else progs[:320].rsplit(" ", 1)[0].rstrip(",;:") + "…"
            df.at[i, "description"], df.at[i, "description_source"] = short, f"CRA charity return ({year})"
    print(f"charities matched: {hits} listings")
    return df


SITE_HOURS_UNREADABLE = re.compile(r"(?i)//(?:www\.)?(?:tpl\.ca|torontopubliclibrary\.ca)/")
PART_WEEK = re.compile(r"(?i)\bnot (?:shown|listed|given|stated)\b")  # 'closed other days' is a whole week; 'not shown' is not


def for_residents(t):
    """Readers wrote some notes about the web page itself ('The page lists...', 'no phone number is in the page
    text'); say it about the place, and leave out what only describes the page."""
    t = re.sub(r"\bThe page (also )?lists ", lambda m: "It " + (m.group(1) or "") + "has ", t)
    t = re.sub(r"(?i)\bthe (?:web)?page says (?:that )?", "", t)
    t = re.sub(r"(?i)\bon the page\b", "on their website", t)
    keep = [x for x in re.split(r"(?<=[.;])\s+", t)
            if not re.search(r"(?i)page text|this page (?:covers|is|has)|cookies?\b|visitor.s experience", x)]
    t = " ".join(keep).strip()
    return t[:1].upper() + t[1:] if t else None


def site_checks(df):
    """what organizations' own websites say, as read by a person (check_sites.py, data/site_checks/answers.jsonl).
    Fills empty fields, and replaces values pattern-matched from the same kind of page; never overwrites what a
    source or the organization itself gave. A different address on the site becomes a warning, not a change."""
    path = ROOT / "data" / "site_checks" / "answers.jsonl"
    df["site_checked"], df["site_note"] = None, None
    df["website"] = df.website.map(lambda w: w.strip() if isinstance(w, str) else w)  # 'http://x.com ' matches its answer
    if not path.exists():
        return
    ans = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            a = json.loads(line)
            ans.setdefault(a["website"], []).append(a)
    auto = lambda s: isinstance(s, str) and ("auto-" in s or s.startswith("OpenStreetMap"))
    n = {"hours": 0, "application": 0, "eligibility": 0, "description": 0, "cost": 0, "languages": 0, "email": 0, "notes": 0}
    for i in df.index[df.website.isin(ans.keys())]:
        # one site can have an answer per program ('only': the listings it is about); a later reading replaces an earlier one
        fits = [a for a in ans[df.at[i, "website"]] if not a.get("only") or df.at[i, "name"] in a["only"]]
        if not fits:
            continue
        a = fits[-1]
        df.at[i, "site_checked"] = f"{a['checked']}|{a.get('url') or a['website']}|{a.get('status')}"
        if a.get("status") in ("bad site", "wrong site"):  # spam or a parked domain; or another organization's site
            df.at[i, "website"] = None
            df.at[i, "site_note"] = ("Their old website now shows unrelated content, so we removed the link."
                                     if a["status"] == "bad site" else
                                     "The website on this listing belonged to another organization, so we removed it.")
            n["notes"] += 1
            continue
        if a.get("status") == "not toronto":  # the site shows the place is elsewhere ('Hamiota, Manitoba')
            df.at[i, "is_toronto"] = 0
            n["notes"] += 1
            continue
        if a.get("site_note"):  # a note written by a person reviewing the site, shown as it is
            df.at[i, "site_note"] = a["site_note"]
        elif a.get("status") in ("closed", "moved") or a.get("address_on_site"):
            df.at[i, "site_note"] = (a.get("note") or "") + (f": {a['address_on_site']}" if a.get("address_on_site") else "")
            n["notes"] += 1
        if a.get("status") == "closed":  # the organization says this place or program has closed: no opening hours
            df.at[i, "hours"], df.at[i, "hours_source"] = None, None
        if a.get("status") != "ok":
            continue
        src = f"agency website (read {a['checked']}): {a.get('url') or a['website']}"
        for f in ("hours", "application", "eligibility", "description", "cost", "languages", "email"):
            v = a.get(f)
            if not v:
                continue
            # Toronto Public Library branch pages print a run of days followed by one time, so readers
            # kept only the first day of each run; the library's own open data has the whole week
            if f == "hours" and SITE_HOURS_UNREADABLE.search(a.get("url") or a["website"]):
                continue
            # part of a week ('other days not shown') would make the missing days look closed
            if f == "hours" and PART_WEEK.search(v):
                continue
            if f in ("application", "eligibility", "description"):
                v = for_residents(v)
                if not v:
                    continue
            col = f"{f}_source"
            # hours from a list two or more years old give way to what the organization's own site says now
            stale = f == "hours" and (df.at[i, "hours_source"] if "hours_source" in df.columns else None) in (None, "source")                 and filled(df.at[i, f]) and hours_rank(dict(hours_source=df.at[i, "hours_source"], last_updated=df.at[i, "last_updated"])) == 0
            if not filled(df.at[i, f]) or (col in df.columns and auto(df.at[i, col])) or stale:
                df.at[i, f] = v + (f" ({a['hours_note']})" if f == "hours" and a.get("hours_note") else "")
                if col in df.columns:
                    df.at[i, col] = src
                n[f] += 1
    print("checked against their websites: " + ", ".join(f"{k} {v}" for k, v in n.items() if v))


def tidy_frame(df):
    """one way of writing names, street addresses, postal codes, phone numbers and towns (see tidy.py)"""
    import tidy as TD
    test = df.name.fillna("").str.contains(r"(?i)^\s*test(?:ing)?\b(?:\s+\w+){0,2}\s+(?:listing|record|entry|service)\s*$|^\s*test\s*$")
    if test.any():  # placeholder records some directories publish ('Test Food Listing')
        print(f"dropped test records: {', '.join(df.name[test])}")
        df = df[~test].reset_index(drop=True)
    before = df[["name", "address", "postal_code", "phone"]].astype(str).copy()
    for c in ("name", "program"):
        df[c] = df[c].map(TD.name_case)
    df["city"] = df["city"].map(TD.city_case)
    st = [TD.street(a, c, p) for a, c, p in zip(df.address, df.city, df.postal_code)]
    df["address"] = [s[0] for s in st]
    df["postal_code"] = [s[1] for s in st]
    df["phone"] = df["phone"].map(TD.phone)
    after = df[["name", "address", "postal_code", "phone"]].astype(str)
    print("tidied: " + ", ".join(f"{c} {int((before[c] != after[c]).sum())}" for c in before.columns))
    return df


def build_services(con, src):
    rows = []

    def add(**k):
        base = dict(source_id=None, name=None, program=None, need=None, address=None,
                    city=None, postal_code=None, latitude=None, longitude=None, phone=None,
                    website=None, email=None, eligibility=None, application=None, hours=None,
                    description=None, languages=None, cost=None, tags=None,
                    has_availability=0, available_units=None, last_updated=None, is_toronto=0,
                    record_current=None, extra_needs="")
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

    CENTRAL_INTAKE = ("Beds in the City of Toronto shelter system are given out by Central Intake, open 24 hours a day: "
                      "call 416-338-4766. The phone number shown is Central Intake, not the shelter.")
    if has(con, "raw_tor_shelter_occupancy"):
        sh = q(con, "select * from raw_tor_shelter_occupancy")
        latest = sh["occupancy_date"].max()
        for r in sh[sh["occupancy_date"] == latest].itertuples():
            free = sum(v for v in (num(r.unoccupied_beds), num(r.unoccupied_rooms)) if v)
            add(source_id="tor_shelter_occupancy", name=r.organization_name, program=r.program_name,
                need="housing_shelter", address=r.location_address, city=r.location_city,
                postal_code=r.location_postal_code, has_availability=1, available_units=free,
                eligibility=shelter_who(r.sector, r.program_model, r.overnight_service_type), hours="Overnight", last_updated=latest,
                phone="416-338-4766", application=CENTRAL_INTAKE,
                is_toronto=1)  # every program is in the City of Toronto shelter system

    if has(con, "raw_tor_community_centres"):
        for r in q(con, "select * from raw_tor_community_centres").itertuples():
            lat, lon = point(r.geometry)
            add(source_id="tor_community_centres", name=r.association_of_community_centre_name,
                need="community_hub", address=r.address, city="Toronto", postal_code=r.postal_code,
                latitude=lat, longitude=lon, phone=r.phone, website=strip_html(r.website), email=r.email if filled(r.email) else None,
                hours=r.hours, last_updated=r.currency, is_toronto=1)

    if has(con, "raw_tor_libraries"):
        for r in q(con, "select * from raw_tor_libraries where physicalbranch='1'").itertuples():
            add(source_id="tor_libraries", name=f"Toronto Public Library - {r.branchname}",
                need="community_hub", address=r.address, city="Toronto", postal_code=r.postalcode,
                latitude=num(r.lat), longitude=num(r.long), phone=r.telephone,
                website=r.website, hours=r.hours, application=TPL_CARD, cost="Free",
                description=("Toronto Public Library branch" + (": has " + plural_list(have) if (have := [t for k, t in TPL_FEATURES
                             if str(getattr(r, k, "") or "").strip() in ("1", "Y", "Yes")]) else "") + "."),
                last_updated=src.get("tor_libraries"), is_toronto=1)

    if has(con, "raw_tor_rec_locations"):
        # what each location has (the City's facility inventory) and which drop-ins it runs (the City's weekly schedule)
        REC_HAS = [("Indoor Pool", "an indoor pool"), ("Outdoor Pool", "an outdoor pool"), ("Gymnasium", "a gym"),
                   ("Weight/Cardio Room", "a weight and cardio room"), ("Fitness/Dance Studio", "a fitness studio"),
                   ("Indoor Rink", "an indoor rink"), ("Outdoor Rink", "an outdoor rink"), ("Kitchen", "a kitchen"),
                   ("Community Garden", "a community garden"), ("Splash Pad", "a splash pad"), ("Playground", "a playground")]
        REC_DROPIN = [("Swim", "swimming"), ("Skate", "skating"), ("FitnessTO", "fitness"), ("Sports", "sports"),
                      ("EYS", "youth programs (13 to 24)"), ("Early Years", "early years"), ("Arts", "arts"),
                      ("Hobbies and Interests", "hobbies and games")]
        fac = {}
        if has(con, "raw_tor_rec_facilities"):
            for loc, kind in con.execute("select location_id, facility_type_display_name from raw_tor_rec_facilities"):
                fac.setdefault(str(loc), set()).add(kind)
        drop = {}
        if has(con, "raw_tor_rec_dropin"):
            for loc, sec in con.execute("select location_id, section from raw_tor_rec_dropin"):
                for pre, lbl in REC_DROPIN:
                    if str(sec or "").startswith(pre):
                        drop.setdefault(str(loc), []).append(lbl) if lbl not in drop.get(str(loc), []) else None
                        break

        def rec_about(loc_id, label):
            has_ = [t for k, t in REC_HAS if k in fac.get(str(loc_id), set())]
            ins = drop.get(str(loc_id), [])
            parts = [f"{label}" + (f" with {plural_list(has_)}" if has_ else "") + "."]
            if ins:
                parts.append(f"Drop-in programs this season: {', '.join(ins)}. See Programs for times.")
            return " ".join(parts) if (has_ or ins) else None

        for r in q(con, "select * from raw_tor_rec_locations").itertuples():
            addr = " ".join(str(x) for x in [r.street_no, r.street_no_suffix, r.street_name, r.street_type, r.street_direction] if filled(x))
            kind = str(r.location_type or "").strip().lower()
            if kind in ("park", "garden", "stadium", "outdoor ice rink"):
                continue  # parks and fields are places, not services people look up for help
            need, label = REC_KIND.get(kind, ("community_hub", "City recreation facility"))
            add(source_id="tor_rec_locations", name=r.location_name, program=label, need=need,
                description=rec_about(r.location_id, label),
                tags="City of Toronto recreation" + ("; School" if kind == "school" else ""),
                address=addr, city="Toronto", postal_code=r.postal_code,
                eligibility=f"Accessibility: {str(r.accessibility).lower()}" if filled(r.accessibility) else None,
                website=f"https://www.toronto.ca/explore-enjoy/parks-recreation/places-spaces/parks-and-recreation-facilities/location/?id={r.location_id}" if filled(r.location_id) else None,
                last_updated=src.get("tor_rec_locations"), is_toronto=1)

    if has(con, "raw_tor_child_care"):
        for r in q(con, "select * from raw_tor_child_care").itertuples():
            lat, lon = point(r.geometry)
            run = dt.datetime.strptime(r.run_date, "%d%b%y").date().isoformat()
            ages = [(lbl, int(getattr(r, k) or 0)) for k, lbl in CHILD_CARE_AGES if str(getattr(r, k) or "0").isdigit() and int(getattr(r, k) or 0) > 0]
            subsidy = str(r.subsidy).strip().upper() == "Y"
            cwelcc = str(getattr(r, "cwelcc_flag", "") or "").strip().upper() == "Y"
            add(source_id="tor_child_care", name=r.loc_name, need="child_family", address=r.address,
                city="Toronto", postal_code=r.pcode, latitude=lat, longitude=lon, phone=r.phone,
                description=f"Licensed child care centre ({str(r.auspice).strip().lower()})" + (
                    f" with {r.totspace} spaces: " + ", ".join(f"{n} {lbl}" for lbl, n in ages) if ages and str(r.totspace).isdigit() else "") + ".",
                eligibility=("Children: " + plural_list([lbl for lbl, _ in ages])) if ages else None,
                cost=" ".join(x for x in ["Part of the Canada-Wide Early Learning and Child Care (CWELCC) system." if cwelcc else "",
                                           "Takes the City's child care fee subsidy." if subsidy else ""] if x) or None,
                application=CHILD_CARE_HOW + (" " + CHILD_CARE_SUBSIDY if subsidy else ""),
                last_updated=run, is_toronto=1)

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
                email=r.email if filled(r.email) else None,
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

    if has(con, "raw_mh_raam"):
        for r in q(con, "select * from raw_mh_raam").itertuples():
            add(source_id="mh_raam", name=r.name, program="Rapid Access Addiction Medicine (RAAM) clinic",
                need="mental_health_addictions", address=r.address, latitude=num(r.latitude), longitude=num(r.longitude),
                phone=r.phone, website=r.page, hours=r.hours, eligibility="Usually walk-in; no referral needed",
                last_updated=src.get("mh_raam"), is_toronto=int(str(r.is_toronto) == "1"))

    if has(con, "raw_mh_ywho"):
        for r in q(con, "select * from raw_mh_ywho").itertuples():
            add(source_id="mh_ywho", name=str(r.name).split(" | ")[0], program="Youth Wellness Hub",
                need="mental_health_addictions", address=r.address, phone=r.phone, website=r.url, hours=r.hours,
                eligibility=r.eligibility, last_updated=src.get("mh_ywho"), is_toronto=1)

    if has(con, "raw_mh_scs"):
        for r in q(con, "select * from raw_mh_scs").itertuples():
            add(source_id="mh_scs", name=r.site, program="Supervised consumption / overdose prevention",
                need="mental_health_addictions", address=r.address, city=r.city, eligibility=r.detail,
                last_updated=src.get("mh_scs"), is_toronto=int(is_toronto(r.city)))

    if has(con, "raw_dis_odsp_es"):
        es = q(con, "select * from raw_dis_odsp_es")
        cols = list(es.columns)
        name_c = next(c for c in cols if "provider" in c)
        phone_c = next((c for c in cols if "phone" in c), None)
        for r in es.to_dict("records"):
            raw = str(r.get(name_c) or "")
            em = re.search(r"mailto:([^\"]+)", raw)
            add(source_id="dis_odsp_es", name=strip_html(re.sub(r"<a[^>]*>", "", raw).replace("</a>", "")),
                program="ODSP Employment Supports provider", need="disability", city=r.get("city"),
                phone=re.sub(r"<[^>]+>", "", str(r.get(phone_c) or "")) or None,
                website=("mailto:" + em.group(1)) if em else None, last_updated=src.get("dis_odsp_es"),
                is_toronto=int(is_toronto(r.get("city"))))

    if has(con, "raw_dis_sa_offices"):
        need_of = {"ODSP": "disability", "ACSD": "disability", "OW": "income_financial"}
        for r in q(con, "select * from raw_dis_sa_offices").itertuples():
            add(source_id="dis_sa_offices", name=r.name, program={"ODSP": "Ontario Disability Support Program office",
                "ACSD": "Assistance for Children with Severe Disabilities office", "OW": "Ontario Works office"}.get(r.program, r.program),
                need=need_of.get(r.program, "income_financial"), address=r.address, phone=r.phone, hours=r.hours,
                email=r.email if filled(r.email) else None, eligibility=f"Serves postal areas {r.fsas}",
                last_updated=src.get("dis_sa_offices"), is_toronto=1)

    if has(con, "raw_ind_tor_orgs"):
        for r in q(con, "select * from raw_ind_tor_orgs").itertuples():
            add(source_id="ind_tor_orgs", name=r.locationname, program="Indigenous service organization", need="indigenous",
                address=", ".join(str(x) for x in [r.address, r.suite] if filled(x)), city=r.city, postal_code=r.postcode,
                last_updated=src.get("ind_tor_orgs"), is_toronto=1)

    if has(con, "raw_emp_eoworks"):
        for r in q(con, "select * from raw_emp_eoworks").itertuples():
            add(source_id="emp_eoworks", name=r.name, program=f"Employment Ontario provider ({r.service_types or 'General'})",
                need="employment", address=r.address, city=r.region, postal_code=r.postal_code,
                latitude=num(r.latitude), longitude=num(r.longitude), phone=r.phone, website=r.website or None, email=r.email if filled(r.email) else None,
                hours=r.hours, eligibility=eo_who(r.service_types), last_updated=src.get("emp_eoworks"), is_toronto=int(r.region == "Toronto"))

    if has(con, "raw_tor_earlyon"):
        for r in q(con, "select * from raw_tor_earlyon").itertuples():
            hrs = "; ".join(f"{k}: {v.strip()}" for k, v in [("Drop-in", r.dropinhours), ("Registered", r.registeredhours), ("Virtual", r.virtualhours)] if filled(v))
            add(source_id="tor_earlyon", name=r.program_name, program=f"EarlyON ({r.agency})", need="child_family",
                address=r.full_address, city="Toronto", latitude=num(r.lat), longitude=num(r.lng), phone=r.phone, website=r.website,
                email=next((e for e in (r.email, r.contact_email) if filled(e)), None),
                hours=hrs or None, languages=earlyon_languages(r.languages, r.french_language_program),
                eligibility="; ".join(x for x in [EARLYON_WHO, "French program" if filled(r.french_language_program) else "",
                                                   "Indigenous program" if filled(r.indigenous_program) else ""] if x),
                cost="Free",
                application="Drop in during drop-in hours" + ("; some programs need registration" if filled(r.registeredhours) else "") + ".",
                extra_needs="indigenous" if filled(r.indigenous_program) else "",
                last_updated=src.get("tor_earlyon"), is_toronto=1)

    if has(con, "raw_tor_subsidized_housing"):
        for r in q(con, "select * from raw_tor_subsidized_housing").itertuples():
            beds = ", ".join(lbl for lbl, v in [("bachelor", r.bachelor), ("1br", r.one_bedroom), ("2br", r.two_bedroom), ("3br", r.three_bedroom), ("4br+", r.four_bedroom)] if v == "Yes")
            add(source_id="tor_subsidized_housing", name=r.building_complex_name, program=f"Subsidized housing ({r.provider_type})",
                need="housing_shelter", address=f"{r.building_street_number} {r.building_address}", city=r.building_city,
                postal_code=r.building_postal_code, latitude=num(r.latitude), longitude=num(r.longitude), website=r.provider_website if filled(r.provider_website) else None,
                eligibility="; ".join(x for x in [f"Units: {beds}" if beds else "", "Seniors building" if r.senior_building == "Yes" else "",
                "Wheelchair-accessible units" if r.wheelchair_accessible_units == "Yes" else ""] if x) or None,
                application=RGI_HOW,
                last_updated=src.get("tor_subsidized_housing"), is_toronto=1)

    curated = Path(__file__).resolve().parent / "data" / "curated" / "places.jsonl"
    if curated.exists():
        for line in curated.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            c = json.loads(line)
            add(source_id="curated_own_site", name=c["name"], need=c["need"], address=c.get("address"), city=c.get("city") or "Toronto",
                postal_code=c.get("postal_code"), phone=c.get("phone"), email=c.get("email"), website=c.get("website"),
                hours=c.get("hours"), description=" ".join(x for x in (c.get("description"), c.get("notes")) if x) or None,
                eligibility=c.get("eligibility"), application=c.get("application"),
                extra_needs=",".join(x for x in (c.get("extra") or "").split(",") if x),
                last_updated=c.get("checked"), is_toronto=1)

    if has(con, "raw_tor_wifi"):
        for r in q(con, "select * from raw_tor_wifi where has_wifi='Y'").itertuples():
            lat, lon = point(r.geometry)
            add(source_id="tor_wifi", name=r.public_name, program=f"Free public Wi-Fi ({r.building_type})", need="community_hub",
                address=r.address, city="Toronto", postal_code=r.postal_code, latitude=lat, longitude=lon, phone=r.telephone,
                website=r.website, last_updated=src.get("tor_wifi"), is_toronto=1)

    if has(con, "raw_tor_washrooms"):
        w = q(con, "select * from raw_tor_washrooms where washroom_status like 'Open%'")
        for (bld, addr), g in w.groupby(["building_description", "address"]):
            lat, lon = point(g.geometry.iloc[0])
            add(source_id="tor_washrooms", name=f"Public washroom - {bld}", program="Public washroom", need="housing_shelter",
                address=addr, city="Toronto", latitude=lat, longitude=lon, hours=g.hours_available.dropna().iloc[0] if g.hours_available.notna().any() else None,
                eligibility="; ".join(x for x in ["Accessible" if (g.accessible_washroom == "Yes").any() else "", "Gender-inclusive" if (g.gender_inclusive == "Yes").any() else ""] if x) or None,
                last_updated=src.get("tor_washrooms"), is_toronto=1)

    if has(con, "raw_on_hospitals"):
        for r in q(con, "select * from raw_on_hospitals").itertuples():
            add(source_id="on_hospitals", name=r.hospital_site, program=f"Hospital ({r.corporation})", need="health",
                address=str(r.address).replace("\xa0", " "), city=r.city, postal_code=(POSTAL_RX.search(str(r.address)) or [None])[0],
                last_updated=src.get("on_hospitals"), is_toronto=int(is_toronto(r.city)))

    if has(con, "raw_on_physio"):
        for r in q(con, "select * from raw_on_physio").itertuples():
            add(source_id="on_physio", name=r.operating_name, program=r.type_of_facility, need="health", address=r.clinic_address,
                city=r.city, postal_code=r.postal_code, phone=r.clinic_phone,
                email=r.clinic_email if filled(r.clinic_email) else None, eligibility="Publicly funded (OHIP) physiotherapy",
                last_updated=src.get("on_physio"), is_toronto=int(is_toronto(r.city) or toronto_postal(r.postal_code)))

    if has(con, "raw_on_cymh"):
        cy = q(con, "select publicname, physicaladdress1, physicalcity, physicalpostalcode, latitude, longitude, phonenumberbusinessline, "
                    "websiteaddress, emailaddressmain, hours, eligibility, applicationprocess, taxonomyterms, updatedon, "
                    "agencydescription, languagesoffered, feestructuresource from raw_on_cymh")
        # this provincial list also carries employment, housing, settlement and other services run by the same
        # agencies; file those under what they are, not under mental health
        reclass = [(r"employment|job|career|work\b", "employment", "Employment service"),
                   (r"housing|shelter|homeless", "housing_shelter", "Housing service"),
                   (r"food|meal|nutrition", "food", "Food program"),
                   (r"legal|law\b", "legal", "Legal service"),
                   (r"newcomer|settlement|immigra|refugee", "settlement_newcomer", "Newcomer service"),
                   (r"early ?on|child ?care|parent", "child_family", "Child and family program")]
        for r in cy.itertuples():
            if not filled(r.publicname):  # French copies of the English rows, without a name
                continue
            need, program = "mental_health_addictions", "Child and youth mental health service"
            # "Agency - Employment Services at Agency - Location": judge by the service part, not the agency's name
            parts = str(r.publicname).split(" - ")
            service = parts[1].split(" at ")[0] if len(parts) > 1 else parts[0]
            for pat, n, label in reclass:
                if re.search(pat, service, re.I) and not re.search(r"mental|counsell|therap|crisis", service, re.I):
                    need, program = n, label
                    break
            add(source_id="on_cymh", name=cymh_name(r.publicname), program=program, need=need,
                address=r.physicaladdress1, city=r.physicalcity, postal_code=r.physicalpostalcode, latitude=num(r.latitude),
                longitude=num(r.longitude), phone=r.phonenumberbusinessline, website=r.websiteaddress, hours=r.hours,
                email=r.emailaddressmain if filled(r.emailaddressmain) else None,
                description=r.agencydescription if filled(r.agencydescription) else None,
                languages=r.languagesoffered if filled(r.languagesoffered) else None,
                cost=r.feestructuresource if filled(r.feestructuresource) else None,
                tags=cymh_topics(r.taxonomyterms),
                eligibility=r.eligibility, application=r.applicationprocess, last_updated=str(r.updatedon)[:10] if filled(r.updatedon) else src.get("on_cymh"),
                is_toronto=int(is_toronto(r.physicalcity) or toronto_postal(r.physicalpostalcode)))

    if has(con, "raw_on_child_care"):
        cc = q(con, "select * from raw_on_child_care")
        cc.columns = [c.lower().replace(" ", "_") for c in cc.columns]
        for r in cc[cc["licence_status"].fillna("").str.lower() == "active"].itertuples():
            addr = " ".join(str(x) for x in (r.street_number, r.street_name, r.street_type) if filled(x))
            kind = str(r.program_type_desc or "Child care")
            add(source_id="on_child_care", name=str(r.child_care_site_name or r.licensee_name).strip(),
                program=f"Licensed {kind.lower()}" + (f" (operated by {str(r.licensee_name).strip()})" if filled(r.licensee_name)
                                                       and str(r.licensee_name).strip() != str(r.child_care_site_name).strip() else ""),
                need="child_family", address=addr or None, city=r.city, postal_code=r.postal_code,
                eligibility=child_care_programs(r.program_option),
                languages=r.language_of_service_desc if filled(r.language_of_service_desc) else None,
                tags=f"Licensed child care; {kind}",
                last_updated=str(r.report_snapshot_date)[:10] if filled(r.report_snapshot_date) else src.get("on_child_care"),
                is_toronto=int(str(r.cmsm_dssab_name) == "City of Toronto" or toronto_postal(r.postal_code)))

    if has(con, "raw_org_ymca"):
        def ymca_need(url, name):
            t = f"{url} {name}".lower()
            if re.search(r"employment|immigrant|newcomer", t):
                return "employment", "Employment and newcomer services", "settlement_newcomer"
            if re.search(r"child-care|childcare|before-and-after|early-learning|family-development|home-child", t):
                return "child_family", "Licensed child care", ""
            if re.search(r"camp|outdoor", t):
                return "community_hub", "Camp and outdoor education", "child_family"
            if re.search(r"youth", t):
                return "community_hub", "Youth programs", ""
            return "community_hub", "YMCA centre: health, fitness and community programs", "child_family"
        for r in q(con, "select * from raw_org_ymca").itertuples():
            need, prog, extra = ymca_need(r.url, r.name)
            add(source_id="org_ymca", name=r.name, program=prog, need=need, address=r.street, city=r.city,
                postal_code=r.postal_code, latitude=num(r.latitude), longitude=num(r.longitude), phone=r.phone,
                website=r.url, email=r.email if filled(r.email) else None, hours=r.hours, description=r.description,
                tags="YMCA; " + prog, last_updated=src.get("org_ymca"), extra_needs=extra,
                is_toronto=int(is_toronto(r.city) or toronto_postal(r.postal_code)))

    if has(con, "raw_on_ihbhc"):
        for r in q(con, "select * from raw_on_ihbhc").itertuples():
            add(source_id="on_ihbhc", name=strip_tags_n(r.name), program="Indigenous Healthy Babies Healthy Children", need="indigenous",
                address=strip_tags_n(r.address), phone=strip_tags_n(r.telephone), last_updated=src.get("on_ihbhc"),
                is_toronto=int("toronto" in strip_tags_n(r.address).lower()))

    if has(con, "raw_navigi_on"):
        nav_need = {"housing-homelessness": "housing_shelter", "food-nutrition": "food", "health-care-medical": "health",
                    "mental-health-addictions": "mental_health_addictions", "emergency-crisis": "mental_health_addictions",
                    "justice-legal": "legal", "income-financials": "income_financial", "employment-work": "employment",
                    "education-training": "education_training", "mobility-accessibility": "disability",
                    "childcare-parenting": "child_family", "language-translation": "settlement_newcomer",
                    "wellness-recreation": "community_hub", "culture-spirituality": "community_hub",
                    "hygiene-personal-care": "housing_shelter",
                    "goods-clothing": "housing_shelter", "transportation": "community_hub"}
        order = [n for n, _ in NEEDS]
        nv = q(con, "select name, org, url, cats, lat, lng, verified, stale, tel, website, address, hours, community, "
                    "confidence, inactive, free, no_referral, who, cost from raw_navigi_on where coalesce(inactive,'False') not in ('True','1')")
        for r in nv.itertuples():
            needs = sorted({nav_need[c] for c in str(r.cats or "").split("; ") if c in nav_need}, key=order.index)
            if not needs or needs == ["community_hub"]:  # generic categories only: judge by the name
                kw = next((n for pat, n in NAME_NEED if re.search(pat, str(r.name), re.I)), None)
                if kw:
                    needs = [kw] + [n for n in needs if n != kw]
            prog = "; ".join(x for x in [r.org if filled(r.org) and r.org != r.name else "", "free" if str(r.free) in ("True", "1") else "",
                                         "no referral needed" if str(r.no_referral) in ("True", "1") else ""] if x)
            add(source_id="navigi_on", name=r.name, program=prog or None, need=needs[0] if needs else "community_hub",
                address=r.address if filled(r.address) and r.address != r.community else None, city=r.community,
                latitude=num(r.lat), longitude=num(r.lng), phone=r.tel if filled(r.tel) else None,
                website=r.website if filled(r.website) else r.url, hours=r.hours if filled(r.hours) else None,
                eligibility=navigi_who(r.who), tags=navigi_tags(r.cats),
                cost="Free" if str(r.free) in ("True", "1") else (r.cost if filled(r.cost) else None),
                application="No referral needed" if str(r.no_referral) in ("True", "1") else None,
                last_updated=r.verified, is_toronto=int(str(r.community) == "Toronto"),
                record_current=int(str(r.stale) not in ("True", "1")), extra_needs=",".join(needs[1:]))

    if has(con, "raw_legal_cleo_specialty"):
        for r in q(con, "select * from raw_legal_cleo_specialty").itertuples():
            add(source_id="legal_cleo_specialty", name=r.name, program="Specialty community legal clinic", need="legal",
                address=r.address, postal_code=r.postal_code, phone=r.phone, website=("https://" + r.website) if filled(r.website) else None,
                description=r.description, last_updated=src.get("legal_cleo_specialty"), is_toronto=int(toronto_postal(r.postal_code)))

    if has(con, "raw_ind_tassc"):
        for r in q(con, "select * from raw_ind_tassc").itertuples():
            add(source_id="ind_tassc", name=r.name, program="TASSC member agency (Indigenous-led)", need="indigenous",
                address=r.address, city="Toronto", phone=r.phone, website=r.website, eligibility=r.description,
                last_updated=src.get("ind_tassc"), is_toronto=1)

    if has(con, "raw_opp_triec"):
        for r in q(con, "select * from raw_opp_triec").itertuples():
            # the partner page shows logos only, so the loader has the web address; use the organization's name
            name, toronto = TRIEC_PARTNERS.get(str(r.name).lower().removeprefix("www."), (r.name, 1))
            add(source_id="opp_triec", name=name, program="Mentoring for newcomer professionals (TRIEC Mentoring Partnership)",
                need="settlement_newcomer", website=r.website,
                description=f"{name} is a partner in the TRIEC Mentoring Partnership (mentoring for newcomer professionals).",
                eligibility="Internationally trained professionals, in Canada under 5 years", last_updated=src.get("opp_triec"), is_toronto=toronto)

    if has(con, "raw_inc_cra_tax_clinics"):
        for r in q(con, "select * from raw_inc_cra_tax_clinics").itertuples():
            add(source_id="inc_cra_tax_clinics", name=r.name, program="Free tax clinic (CVITP)", need="income_financial",
                address=r.address, eligibility="Modest income, simple tax situation; " + str(r.detail), city="Toronto",
                last_updated=src.get("inc_cra_tax_clinics"), is_toronto=1)

    if has(con, "raw_mh_city_lines"):
        for r in q(con, "select * from raw_mh_city_lines").itertuples():
            add(source_id="mh_city_lines", name=r.name, program="Crisis / support line (phone, text or chat)",
                need="mental_health_addictions", phone=r.contact, website=r.url, hours=r.hours, eligibility=r.description,
                last_updated=src.get("mh_city_lines"), is_toronto=1)

    if has(con, "raw_on_salc"):
        for r in q(con, "select * from raw_on_salc").itertuples():
            add(source_id="on_salc", name=re.sub(r"^\d+\)\s*", "", str(r.seniors_active_living_centre_programs)), program="Seniors Active Living Centre",
                need="community_hub", city=r.city_of_organization, eligibility="Older adults", last_updated=src.get("on_salc"),
                is_toronto=int(is_toronto(r.city_of_organization)))

    if has(con, "raw_tor_heat_relief"):  # air-conditioned and cool spaces the City lists for hot days
        days = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
        for r in q(con, "select * from raw_tor_heat_relief").itertuples():
            hrs = "; ".join(f"{d.capitalize()} {getattr(r, d + 'open')}-{getattr(r, d + 'close')}" for d in days
                            if filled(getattr(r, d + "open", None)) and filled(getattr(r, d + "close", None)))
            lat, lon = point(r.geometry)
            kind = str(r.locationtypedesc or "").strip()
            add(source_id="tor_heat_relief", name=str(r.locationname or "").strip(), program=f"Cool space on hot days ({kind.lower()})" if kind else "Cool space on hot days",
                need="community_hub", address=r.address, city="Toronto", latitude=lat, longitude=lon, phone=r.phone, website=r.url,
                hours=hrs or None, eligibility=r.eligibility if filled(r.eligibility) else "Anyone, during heat warnings and hot weather",
                description=("Part of the City's Heat Relief Network: an air-conditioned or cool place to go in hot weather. "
                             + (str(r.notes) if filled(r.notes) else "")).strip(),
                cost="Free", tags="Heat relief", last_updated=src.get("tor_heat_relief"), is_toronto=1)

    if has(con, "raw_tor_ltc"):  # long-term care homes (admission is arranged by Ontario Health atHome)
        for r in q(con, "select * from raw_tor_ltc").itertuples():
            lat, lon = point(r.geometry)
            extras = [x for x, on in (("respite stays", r.respite), ("convalescent care", r.convalesce),
                                      ("an adult day program", r.adult_day_program)) if str(on).strip() in ("1", "Yes", "Y")]
            add(source_id="tor_ltc", name=str(r.name or "").strip(), program="Long-term care home", need="health",
                address=r.address_full, city="Toronto", postal_code=r.postal_code, latitude=lat, longitude=lon,
                phone=r.telephone if filled(r.telephone) else None,
                description=f"Long-term care home with {r.beds} beds" + (f", offering {plain_list(extras)}." if extras else "."),
                eligibility="Adults who need care and help with daily living around the clock",
                application="Admission to long-term care is arranged by Ontario Health atHome: call 310-2222 (no area code).",
                last_updated=src.get("tor_ltc"), is_toronto=1)

    if has(con, "raw_tor_sexual_health"):  # one clinic over several rows: hours and services on the rows below its name
        cur = None
        for r in q(con, "select * from raw_tor_sexual_health").itertuples():
            if filled(r.clinic_name):
                if cur:
                    add(**cur)
                cur = dict(source_id="tor_sexual_health", name=str(r.clinic_name).strip(), program="Sexual health clinic",
                           need="health", address=r.address, city="Toronto", phone=r.contact_number, hours_list=[],
                           services=[], last_updated=src.get("tor_sexual_health"), is_toronto=1)
            if not cur:
                continue
            for h in (r.operational_hours, r.unnamed_5):
                if filled(h) and re.search(r"\d", str(h)):
                    cur["hours_list"].append(str(h).strip())
            if filled(r.services):
                cur["services"].append(str(r.services).strip())
        if cur:
            add(**cur)
        for row in rows:
            if row.get("source_id") == "tor_sexual_health" and "hours_list" in row:
                hl, sv = row.pop("hours_list"), row.pop("services")
                row["hours"] = "; ".join(hl) or None
                row["description"] = ("Services: " + plain_list([s[0].lower() + s[1:] if s[1:2].islower() else s for s in sv]) + ".") if sv else None
                row["cost"] = "Free" if any("free" in s.lower() for s in sv) else None
                row["tags"] = "Sexual health"

    if has(con, "raw_on_salc_locations"):  # Seniors Active Living Centres, with their address and phone
        for d in q(con, "select * from raw_on_salc_locations").to_dict("records"):
            r = pd.Series(d)
            city = str(r.city_ville or "").strip()
            line2 = str(d.get("2nd_address_line") or "")  # the street, when line 1 names a building
            addr = r.address if re.search(r"\d", str(r.address or "")) or not filled(line2) else line2
            add(source_id="on_salc_locations", name=str(r.organization_name or "").strip(), program="Seniors Active Living Centre",
                need="community_hub", address=addr, city=city, postal_code=r.postal_code_code_postale,
                latitude=num(r.latitude), longitude=num(r.longitude), phone=r.phone_number, website=r.url_english,
                eligibility="Older adults (usually 55 and over)",
                description="Social, recreational and wellness programs for older adults, funded by the Government of Ontario.",
                last_updated=src.get("on_salc_locations"), is_toronto=int(is_toronto(city)))

    if has(con, "raw_adp_vendors"):  # where people get government-funded mobility, hearing and communication aids
        adp = q(con, "select * from raw_adp_vendors")
        for (vendor, addr, city), g in adp.groupby(["vendor", "address", "city"], dropna=False):
            kinds = sorted(set(g.program_kind.dropna()))
            devices = sorted(set(g.device.dropna()))[:8]
            add(source_id="adp_vendors", name=str(vendor).strip(), program="Assistive Devices Program vendor: " + plain_list([k.lower() for k in kinds]),
                need="disability", address=addr, city=city, postal_code=g.postal_code.iloc[0], phone=g.telephone.iloc[0],
                email=g.e_mail.iloc[0] if "e_mail" in g else None,
                description=f"Registered with Ontario's Assistive Devices Program (ADP) for {plain_list([d.lower() for d in devices])}."
                if devices else "Registered with Ontario's Assistive Devices Program (ADP).",
                eligibility="Ontario residents with a valid health card and a long-term physical disability; ADP usually pays 75% of the cost",
                application="You need an assessment by an ADP-registered assessor (often a doctor, audiologist or therapist) first.",
                last_updated=src.get("adp_vendors"), is_toronto=int(is_toronto(city)))

    if has(con, "submitted_programs"):  # new programs sent in by agencies through the site, approved by a person
        needs = dict(NEEDS)
        for r in q(con, "select * from submitted_programs where kind='program'").itertuples():
            city = (r.city or "Toronto").strip()
            add(source_id="submitted", name=f"{r.organization} - {r.title}" if r.title and r.title != r.organization else r.organization,
                program=r.title, need=r.need if r.need in needs else "community_hub", address=r.address, city=city,
                phone=r.phone, email=r.email, website=r.website, description=r.description, eligibility=r.who_for,
                application=r.how_to_get_in, hours=r.hours, cost=r.cost, languages=r.languages,
                last_updated=str(r.approved_at or "")[:10], record_current=1, is_toronto=int(is_toronto(city)))

    df = pd.DataFrame(rows)
    for c in ("name", "program", "hours", "description", "eligibility", "application", "address"):
        # an en dash some sources lost in transit (shown as a replacement character)
        df[c] = df[c].map(lambda v: re.sub(r"\s*�\s*", " – ", v) if isinstance(v, str) and re.search(r"\s�|�\s", v) else v)
    text = (df.name.fillna("") + " " + df.program.fillna("")).str.lower()
    df["also_needs"] = df.extra_needs.fillna("").map(lambda x: x + "," if x else "")
    for need, rx in TAGS.items():
        hit = text.str.contains(rx, regex=True) & (df.need != need)
        df.loc[hit, "also_needs"] = df.loc[hit, "also_needs"] + need + ","
    df["hours_source"] = df.hours.map(lambda h: "source" if filled(h) else None)
    if has(con, "web_hours"):  # item 1: hours auto-extracted from agencies' own websites (verify before use)
        from enrich_hours import opening_hours_only  # drops worship times, dated events, online meetings
        wh = {w: opening_hours_only(h) for w, h in con.execute("select website, hours from web_hours where hours is not null")}
        wh = {w: h for w, h in wh.items() if h}
        miss = df.hours.map(lambda h: not filled(h)) & df.website.isin(wh.keys())
        df.loc[miss, "hours"] = df.loc[miss, "website"].map(wh)
        df.loc[miss, "hours_source"] = "agency website (auto-extracted, verify)"
        print(f"hours added from agency websites: {int(miss.sum())}")
    df["description_source"] = df.description.map(lambda v: "source" if filled(v) else None)
    df["application_source"] = df.application.map(lambda v: "source" if filled(v) else None)
    if has(con, "web_about"):  # what they do / how to get in, read from agencies' own websites (verify before use)
        wa = {w: (d, a, don, aon) for w, d, a, don, aon in con.execute(
            "select website, description, access, description_on, access_on from web_about "
            "where description is not null or access is not null")}
        # a site-wide summary on a government portal says nothing about one place
        dup = {d for (d,) in con.execute("select description from web_about where description is not null and "
                                         "(website like '%toronto.ca%' or website like '%tpl.ca%') "
                                         "group by description having count(*) >= 3")}
        # a page that many different listings link to (torontohousing.ca/rent for 370 buildings) describes the portal
        shared = set(df.website.value_counts().loc[lambda v: v >= 10].index)
        n_d = n_a = 0
        for i in df.index[df.website.isin(wa.keys()) & ~df.website.isin(shared)]:
            d, a, don, aon = wa[df.at[i, "website"]]
            fix = lambda s: re.sub(r"([a-z)])([.!?])([A-Z])", r"\1\2 \3", s) if isinstance(s, str) else s  # "appointment.For"
            d, a = fix(d), fix(a)
            if d and re.search(r"(?i)\bcookies?\b|visitor.s experience|privacy policy|^hours & information", d):
                d = None  # a cookie notice or a page header, not what the organization does
            if d and re.search(r"(?i)/events?/|/category/|/calendar\b", str(don or df.at[i, "website"])):
                d = None  # an events or category page's summary is the whole site's, not this program's
            if d and d not in dup and not filled(df.at[i, "description"]):
                df.at[i, "description"], df.at[i, "description_source"] = d, f"agency website (auto-read, verify): {don}"
                n_d += 1
            if a and not filled(df.at[i, "application"]):
                df.at[i, "application"], df.at[i, "application_source"] = a, f"agency website (auto-read, verify): {aon}"
                n_a += 1
        print(f"from agency websites: {n_d} descriptions, {n_a} how-to-get-in notes")
    site_checks(df)
    df["forms"] = None
    if has(con, "web_forms"):  # referral, intake and registration forms linked from the agency's own site
        forms = {}
        for w, u, lab, kind in con.execute("select website, url, label, kind from web_forms order by kind, label"):
            forms.setdefault(w, []).append({"url": u, "label": lab, "kind": kind})
        hit = df.website.isin(forms.keys())
        df.loc[hit, "forms"] = df.loc[hit, "website"].map(lambda w: json.dumps(forms[w][:4]))
        print(f"forms linked: {int(hit.sum())} listings")
    df, arch = apply_suppressions(con, df)
    if len(arch):
        arch.to_sql("services_archived", con, if_exists="replace", index=False)
    print(f"archived (dead website or suppressed): {len(arch)}; kept but flagged broken: {int((df.website_status.fillna('').str.startswith('website broken')).sum())}")
    df = df.reset_index(drop=True)
    df = tidy_frame(df)
    # lists the publisher has not updated in over three years: their records count as unconfirmed, unless a current
    # source lists the same place (dedupe keeps the newest status of a merged group)
    cutoff = (pd.Timestamp.now() - pd.DateOffset(years=3)).strftime("%Y-%m-%d")
    old_lists = {s for s, d in src.items() if d and str(d)[:10] < cutoff}
    old_rows = df.source_id.isin(old_lists) & df.record_current.isna()
    df.loc[old_rows, "record_current"] = 0
    print(f"records from lists not updated since {cutoff}: {int(old_rows.sum())} ({', '.join(sorted(old_lists))})")
    df["geo_source"] = df.latitude.notna().map({True: "source", False: None})
    df, hits = geocode_toronto(con, df)
    print(f"geocoded {hits} Toronto services from City address points")
    if has(con, "geo_cache"):  # what the City's address points did not place: OpenStreetMap (enrich_geo.py), inside Toronto only
        gc = {qq: (la, lo) for qq, la, lo in con.execute("select query, latitude, longitude from geo_cache where status='found'")}
        n_g = 0
        for i in df.index[df.latitude.isna() & df.address.map(filled)]:
            pc = df.at[i, "postal_code"]
            hit = gc.get(f"{df.at[i, 'address']}, Toronto, ON{(' ' + pc) if filled(pc) else ''}")
            if hit and 43.58 <= hit[0] <= 43.86 and -79.64 <= hit[1] <= -79.11:
                df.at[i, "latitude"], df.at[i, "longitude"], df.at[i, "geo_source"] = hit[0], hit[1], "OpenStreetMap (Nominatim)"
                n_g += 1
        print(f"geocoded {n_g} more from OpenStreetMap")
    print(f"Indigenous-led organizations tagged: {tag_indigenous(df)}")
    df = dedupe(df)
    print(f"duplicate records grouped: {int(df.is_duplicate.sum())}")
    df, filled_n = fill_contacts(df)
    print(f"contact details filled from matching listings: {filled_n}")
    df = place_context(con, df)
    df = osm_hours_fill(con, df)
    df = match_charities(con, df)
    df = text_facts(df)
    df = apply_agency_updates(con, df)
    df = record_history(con, df)
    if "conflicts" not in df:
        df["conflicts"] = None
    print(f"listings where sources disagree: {int(df.conflicts.notna().sum())}")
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
        frame("on_college_programs", "college program", cp.aps_title, cp.cip_title_english, cp.college.map(COLLEGES).fillna(cp.college),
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

    if has(con, "raw_freehire_postings"):
        fh = q(con, "select * from raw_freehire_postings")
        if len(fh):
            frame("freehire_postings", "job posting (freehire)", fh.title, fh.category, fh.location,
                  fh.posted_at.str[:10], fh.company, 1, fh.apply_url)

    if has(con, "raw_tor_events"):
        ev = q(con, "select * from raw_tor_events")
        frame("tor_events", "city event", ev.name, ev.category, ev.location, ev.start.str[:10],
              ev.free.map(lambda v: "free" if v == "Yes" else ""), 1, ev.url)

    if has(con, "raw_on_indigenous_programs"):
        ip = q(con, "select * from raw_on_indigenous_programs")
        frame("on_indigenous_programs", "Indigenous Institute program", ip.program, ip.in_demand_career, ip.institute,
              src.get("on_indigenous_programs"), ip.credential, 0, ip.program_webpage)

    if has(con, "raw_on_security_training"):
        st = q(con, "select * from raw_on_security_training")
        frame("on_security_training", "licence training (security guard)", st.name, st.type_of_training, st.location,
              src.get("on_security_training"), st.telephone, st.location.fillna("").str.lower().isin(TORONTO).astype(int))

    if has(con, "raw_on_wah_training"):
        wh = q(con, "select * from raw_on_wah_training")
        city = wh.city.fillna("").str.replace(r",.*$", "", regex=True).str.strip().str.lower()
        frame("on_wah_training", "certification training (Working at Heights)", wh.provider, wh.delivery_method, wh.city,
              wh.approval_date, wh.language, city.isin(TORONTO).astype(int), wh.website)

    if has(con, "services"):
        sv = q(con, "select service_id, source_id, name, program, need, address, website, is_toronto from services "
                    "where coalesce(is_duplicate,0)=0")
        txt = (sv.name.fillna("") + " " + sv.program.fillna("")).str.lower()
        label = dict(NEEDS)
        # "mentoring", "mentorship", "peer mentor", "mentors": not "Mentor College" (a private school)
        mentor = sv[txt.str.contains(r"mentor(?:ing|ship|s)\b|peer mentor|mentor program", regex=True)
                    & ~txt.str.contains(r"mentor college|^school \(", regex=True)]
        # a row named only for the organization says which program it is ("ACCES Employment - Mentoring for ...")
        bare = ~mentor.name.fillna("").str.contains(r"(?i)mentor") & mentor.program.fillna("").str.contains(r"(?i)mentor")
        mtitle = mentor.name.where(~bare, mentor.name + " - " + mentor.program.fillna("").str.replace(r"\s*\(.*\)\s*$", "", regex=True))
        frame("services", "mentoring program", mtitle, mentor.need.map(label), mentor.address, None,
              mentor.service_id, mentor.is_toronto, mentor.website)
        vol = sv[txt.str.contains(r"\bvolunteer", regex=True)]
        frame("services", "volunteer opportunity", vol.name, vol.need.map(label), vol.address, None,
              vol.service_id, vol.is_toronto, vol.website)

    if has(con, "submitted_volunteer"):  # volunteer roles sent in by organizations, verified and approved by a person
        sv2 = q(con, "select * from submitted_volunteer")
        today = pd.Timestamp.now().strftime("%Y-%m-%d")
        old = (pd.Timestamp.now() - pd.Timedelta(days=90)).strftime("%Y-%m-%d")
        sv2 = sv2[[(not str(c or "")[:10] or str(c)[:10] >= today) and (str(c or "")[:10] or str(a)[:10] >= old)
                   for c, a in zip(sv2.closing_date, sv2.approved_at)]] if len(sv2) else sv2
        if len(sv2):
            how = sv2.how_to_apply.fillna("")
            url = [h if re.match(r"(?i)https?://", h) else (f"mailto:{h}" if "@" in h and " " not in h else
                   (w if str(w or "").startswith("http") else f"https://{w}")) for h, w in zip(how, sv2.org_website)]
            frame("submitted", "volunteer opportunity", sv2.title + " (" + sv2.organization + ")",
                  sv2.commitment.fillna("Volunteer role"), sv2.location.fillna(sv2.city), sv2.closing_date,
                  sv2.description.str[:300], sv2.city.fillna("Toronto").str.lower().isin(TORONTO).astype(int), url)

    if has(con, "raw_tor_youth_employment"):
        ye = q(con, "select * from raw_tor_youth_employment")
        frame("tor_youth_employment", "youth hiring program", ye.program_or_job_source, ye.job_type,
              ye.city_division_agency, ye.reporting_year, "youth employed: " + ye.total_youth_employed.astype(str), 1)

    df = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    for c in ("title", "category", "location"):  # stray spaces; "Full-Time " and "Full-time" are one category
        if c in df:
            df[c] = df[c].map(lambda v: re.sub(r"\s+", " ", v).strip(" ,") or None if isinstance(v, str) else v)
    if "category" in df:
        df["category"] = df["category"].map(lambda v: v[0] + v[1:].lower() if isinstance(v, str) and re.fullmatch(r"[A-Z][a-z]+-[A-Z][a-z]+", v) else v)
    if len(df):  # the same event, course or posting listed more than once (e.g. one row per event category)
        key = [df[c].astype(str).str.lower().str.strip() for c in ("kind", "title", "location", "date")]
        before = len(df)
        df = df[~pd.concat(key, axis=1).duplicated()].reset_index(drop=True)
        print(f"opportunities: dropped {before - len(df)} repeated rows")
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
    one("select min(verified), max(verified) from raw_navigi_on where verified like '20%'", "navigi_on", "listing verified date")
    one("select min(substr(posted_at,1,10)), max(substr(posted_at,1,10)) from raw_freehire_postings", "freehire_postings", "posted_at")
    one("select min(substr(created,1,10)), max(substr(created,1,10)) from raw_adzuna_toronto", "adzuna_toronto", "created")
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
        "education_training": int((ot.kind.isin(["college program", "library program"]) | ot.kind.str.contains("training")).sum()) if len(ot) else 0,
        "community_hub": int((ot.kind.str.startswith("recreation") | (ot.kind == "city event")).sum()) if len(ot) else 0,
    }
    s = services[(services.is_toronto == 1) & (services.get("is_duplicate", 0) == 0)].copy()
    src_current = s.source_id.map(lambda x: (age.get(x) if age.get(x) is not None else 99999) <= 365)
    rc = pd.to_numeric(s.get("record_current"), errors="coerce")
    s["current"] = rc.eq(1).where(rc.notna(), src_current)  # per-record flag (e.g. Navigi 'stale') wins when present
    s["named_only"] = s.address.isna() & s.latitude.isna()
    rows = []
    for need, label in NEEDS:
        sub = s[(s.need == need) | s.also_needs.fillna("").str.contains(need + ",", regex=False)]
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


NOT_EATERY = re.compile(r"(?i)\b(?:shoppers drug mart|drug ?mart|pharma\w*|rexall|no frills|loblaws?|food basics|sobeys|freshco|"
                        r"walmart|dollarama|giant tiger|costco|real canadian|t ?& ?t supermarket|longo'?s|farm boy|whole foods|"
                        r"circle k|7-?eleven|mac'?s|petro-?canada|esso|ultramar|husky|variety|convenience|supermarket|"
                        r"grocery|groceries|the beer store|lcbo|wine rack|smoke shop|tobacco|metro inc|metro store|nutrition|"
                        r"discount|dollar ?(?:store|tree|plus|max)|general store|hardware)\b")
# cuisines a place's name or its OpenStreetMap cuisine tag points to ("Sushi Kaji" and cuisine=sushi are Japanese)
CUISINES = [
    ("japanese", r"japan|sushi|ramen|izakaya|udon|soba|teriyaki|tonkatsu|katsu|yakitori|bento|omakase|donburi|onigiri|tempura|matcha"),
    ("chinese", r"chinese|dim ?sum|dumpling|szechuan|sichuan|hunan|cantonese|hot ?pot|wonton|congee|shanghai|peking|xi'?an|lanzhou|bbq house"),
    ("korean", r"korea|bibimbap|bulgogi|kbbq|tofu house|pocha|seoul|tteok"),
    ("vietnamese", r"vietnam|\bpho\b|banh ?mi|saigon|hanoi|bun bo"),
    ("thai", r"\bthai|bangkok|pad thai|siam"),
    ("indian", r"india|tandoor|curry|biryani|dosa|masala|punjab|bombay|delhi|mumbai|chaat|tiffin|sweets? (?:and|&) restaurant"),
    ("pakistani", r"pakistan|karahi|nihari|lahore|karachi"),
    ("sri lankan", r"sri lanka|lankan|kothu|hoppers"),
    ("filipino", r"filipin|lechon|manila|pinoy|kamayan"),
    ("middle eastern", r"shawarma|falafel|kebab|kabob|lebanese|persian|iranian|syrian|turkish|manakish|man'?oushe|mezze"),
    ("greek", r"greek|souvlaki|gyro|taverna"),
    ("italian", r"italian|trattoria|osteria|ristorante|pasta|pizzeria|gelato"),
    ("pizza", r"pizz"),
    ("mexican", r"mexic|taco|taqueria|burrito|cantina|quesadilla"),
    ("latin american", r"latin|salvador|pupusa|colombian|peruvian|venezuelan|arepa|brazil"),
    ("caribbean", r"caribbean|jamaica|jerk|roti|trinidad|guyan|island"),
    ("ethiopian", r"ethiopia|eritrea|injera|habesha"),
    ("african", r"africa|nigeria|ghana|somali|jollof|suya"),
    ("portuguese", r"portugu|churrasq|piri|frango"),
    ("burger", r"burger"),
    ("chicken", r"chicken|wings?\b|fried chick"),
    ("seafood", r"seafood|fish|oyster|lobster|crab"),
    ("bakery", r"baker|patisserie|boulanger|pastr|croissant|bagel"),
    ("coffee", r"coffee|espresso|caf[eé]\b|roaster"),
    ("dessert", r"dessert|ice cream|gelato|bubble tea|boba|donut|doughnut|cake"),
    ("vegetarian", r"vegan|vegetarian|plant[- ]based"),
    ("halal", r"halal"),
]
CUISINE_RE = [(c, re.compile(rf"(?i){pat}")) for c, pat in CUISINES]


def cuisines_of(name, tag):
    """the cuisines a place is: its OpenStreetMap tag (sushi;ramen) and what its name says, in plain words"""
    found = [t.strip().replace("_", " ") for t in str(tag or "").split(";") if t.strip()]
    text = f"{name or ''} {tag or ''}".replace("_", " ")
    for c, rx in CUISINE_RE:
        if rx.search(text) and c not in found:
            found.append(c)
    return ", ".join(dict.fromkeys(found)) or None


# kitchens that serve their own people, not the public (often run by a caterer holding an eating licence)
INSTITUTION = re.compile(r"(?i)\b(?:schools?|pre-?school|play-?school|collegiate|secondary|elementary|cafeteria|staff|snp|student nutrition|academy|"
                         r"college|universit\w*|campus|residence|hospital|nursing|long[- ]term care|retirement|day ?care|"
                         r"child ?care|nursery|montessori|church|synagogue|mosque|temple|seniors?|institute|"
                         r"food services?|camp)\b")
# even when OpenStreetMap maps it as a café ('Old School' is a restaurant; 'X Secondary School' is not)
NOT_PUBLIC = re.compile(r"(?i)\b(?:(?:public|secondary|elementary|catholic|separate|junior|middle|high|prep|private|nursery)\s+school|"
                        r"collegiate|cafeteria|staff|snp|student nutrition|pre-?school|play-?school|day ?care|child ?care|"
                        r"nursery|montessori|campus|school age)\b|\b\w+ school - ")
FOOD_KIND = {"restaurant": "Restaurant", "fast_food": "Take-out", "cafe": "Café", "bar": "Bar", "pub": "Pub",
             "ice_cream": "Ice cream", "food_court": "Food court", "biergarten": "Bar"}
FOOD_LICENCE_KIND = {"EATING OR DRINKING ESTABLISHMENT": "Restaurant, café or bar",
                     "TAKE-OUT OR RETAIL FOOD ESTABLISHMENT": "Take-out or food shop"}


def build_food_places(con):
    """Places to eat: a separate map, not part of the help directory. Every food premises Toronto Public Health
    inspects (DineSafe) that is a place people go to eat: it matches a restaurant, café, take-out, bar or pub in
    OpenStreetMap, or holds an eating or take-out business licence (school, hospital and daycare kitchens drop out).
    OpenStreetMap adds the kind, cuisine and opening hours; DineSafe gives the latest inspection."""
    if not has(con, "raw_tor_dinesafe"):
        return pd.DataFrame()
    import math
    ds = q(con, "select * from raw_tor_dinesafe").rename(columns={"estid": "estId", "estname": "estName", "inspectionstatus": "inspectionStatus",
        "inspectiondate": "inspectionDate", "deficiencydesc": "deficiencyDesc", "outcomedesc": "OutcomeDesc"})
    ds["inspectionDate"] = ds.inspectionDate.astype(str)
    latest = ds.sort_values("inspectionDate").groupby("estId").tail(1).set_index("estId")
    # findings in each place's latest inspection
    last_date = latest.inspectionDate.to_dict()
    found = ds[ds.apply(lambda r: r.inspectionDate == last_date.get(r.estId) and filled(r.deficiencyDesc), axis=1)]
    n_found = found.groupby("estId").deficiencyDesc.nunique().to_dict()
    crucial = found[found.severity.fillna("").str.startswith("C")].groupby("estId").size().to_dict()
    places = latest.reset_index()
    places["address"] = places.address.fillna("").str.replace(r"\s+None\b", "", regex=True).str.strip()
    places["postal_code"] = places.address.str.extract(r"([A-Z]\d[A-Z] ?\d[A-Z]\d)\s*$", expand=False)
    places["street"] = places.address.str.replace(r"\s*[A-Z]\d[A-Z] ?\d[A-Z]\d\s*$", "", regex=True).str.strip()
    places["lat"], places["lon"] = pd.to_numeric(places.latitude, errors="coerce"), pd.to_numeric(places.longitude, errors="coerce")
    places = places[places.lat.notna()]

    words = lambda n: {w for w in re.findall(r"[a-z0-9]+", str(n).lower().replace("&", " and ")) if len(w) > 2
                       and w not in ("the", "and", "restaurant", "cafe", "inc", "ltd", "limited", "toronto", "bar", "grill", "kitchen", "food", "foods")}
    # OpenStreetMap places, in a grid of about 100 m cells for the distance search
    osm = q(con, "select * from raw_osm_food") if has(con, "raw_osm_food") else pd.DataFrame()
    cell = lambda la, lo: (int(la * 900), int(lo * 650))
    grid = {}
    for r in osm.itertuples():
        grid.setdefault(cell(r.latitude, r.longitude), []).append(r)

    def osm_match(r):
        a, b = cell(r.lat, r.lon)
        mine, best, best_s = words(r.estName), None, 0
        for da in (-1, 0, 1):
            for db in (-1, 0, 1):
                for o in grid.get((a + da, b + db), []):
                    d = math.hypot((o.latitude - r.lat) * 111_000, (o.longitude - r.lon) * 80_000)
                    if d > 80:
                        continue
                    theirs = words(o.name)
                    s = len(mine & theirs) / max(1, min(len(mine), len(theirs))) if mine and theirs else 0
                    if s >= 0.5 and s - d / 1000 > best_s:
                        best, best_s = o, s - d / 1000
        return best

    lic = q(con, "select * from raw_tor_food_licences") if has(con, "raw_tor_food_licences") else pd.DataFrame()
    by_street = {}
    for r in lic.to_dict("records"):
        by_street.setdefault(street_key(r.get("licence_address_line_1") or ""), []).append(r)

    def lic_match(r):
        cands = by_street.get(street_key(r.street) or "-", [])
        if not cands:
            return None
        mine = words(r.estName)
        scored = [(len(mine & words(c.get("operating_name"))) / max(1, len(mine)), c) for c in cands]
        s, c = max(scored, key=lambda x: x[0])
        return c if s >= 0.5 or len(cands) == 1 else None

    out = []
    for r in places.itertuples():
        o, l = osm_match(r), lic_match(r)
        if o is None and l is None:
            continue  # not a place people go to eat (institutional kitchens, groceries without a food licence)
        if o is None and NOT_EATERY.search(str(r.estName)):
            continue  # a drugstore, grocer, gas station or convenience store with a take-out food licence
        if INSTITUTION.search(str(r.estName)) and (o is None or NOT_PUBLIC.search(str(r.estName))):
            continue  # a school, staff or student cafeteria, hospital, care home or place of worship: not open to the public
        hours = o.opening_hours if o is not None and filled(o.opening_hours) else None
        out.append(dict(
            food_id=r.estId, name=TD_name(r.estName), kind=FOOD_KIND.get(o.kind) if o is not None else FOOD_LICENCE_KIND.get(l["category"]),
            cuisine=cuisines_of(r.estName, o.cuisine if o is not None and filled(o.cuisine) else None),
            address=TD_street(r.street, r.postal_code), postal_code=r.postal_code, phone=r.phone if filled(r.phone) else (o.phone if o is not None else None),
            latitude=round(r.lat, 6), longitude=round(r.lon, 6), hours=hours,
            hours_source="OpenStreetMap (community-mapped, verify)" if hours else None,
            website=o.website if o is not None and filled(o.website) else None,
            inspection_status=r.inspectionStatus, inspection_date=str(r.inspectionDate)[:10],
            inspection_findings=int(n_found.get(r.estId, 0)), inspection_crucial=int(crucial.get(r.estId, 0)),
            wheelchair=o.wheelchair if o is not None else None, takeaway=o.takeaway if o is not None else None,
            halal=o.diet_halal if o is not None else None, vegetarian=o.diet_vegetarian if o is not None else None,
            vegan=o.diet_vegan if o is not None else None,
            licence=l["category"] if l is not None else None, osm_id=o.osm_id if o is not None else None))
    df = pd.DataFrame(out)
    # one place can have an old and a new DineSafe record (a new owner, a re-registration): keep the latest
    # inspection of the same name within about 40 m
    df["_k"] = df.name.str.lower().str.replace(r"[^a-z0-9]+", "", regex=True) + "|" + (df.latitude * 2500).round().astype(int).astype(str)         + "|" + (df.longitude * 1800).round().astype(int).astype(str)
    before = len(df)
    df = df.sort_values("inspection_date").drop_duplicates("_k", keep="last").drop(columns="_k")
    print(f"places to eat: {before - len(df)} older records of the same place dropped")
    df.to_sql("food_places", con, if_exists="replace", index=False)
    con.execute("CREATE INDEX IF NOT EXISTS food_places_ll ON food_places(latitude, longitude)")
    print(f"places to eat: {len(df)} of {len(places)} DineSafe premises; with hours {int(df.hours.notna().sum())}, "
          f"cuisine {int(df.cuisine.notna().sum())}, matched to OpenStreetMap {int(df.osm_id.notna().sum())}")
    return df


def TD_street(a, pc):
    import tidy as TD
    if not isinstance(a, str) or not a:
        return a
    if sum(c.isupper() for c in a) > sum(c.islower() for c in a):  # '899 QUEEN ST E' -> '899 Queen St E'
        a = a.title()
    return TD.street(a, "Toronto", pc)[0]


def TD_name(n):
    import tidy as TD
    return TD.name_case(n) if isinstance(n, str) else n


def main():
    con = sqlite3.connect(DB)
    src = dict(con.execute("select source_id, publisher_last_updated from sources").fetchall())
    services = build_services(con, src)
    opps = build_opportunities(con, src)
    sys.path.insert(0, str(Path(__file__).resolve().parent))  # -I leaves the script folder off the path
    import build_jobs
    jobs = build_jobs.build(con)
    print(f"jobs table: {len(jobs)} postings")
    build_food_places(con)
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
