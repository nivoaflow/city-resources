"""Build portal/er_sites.json: every emergency department and urgent care centre in Ontario, once.

Three lists name the same places differently, and this joins them:
  - Ontario Health's monthly "Time spent in emergency departments" (the official figures, by hospital site);
  - ER Compass's live list (waits that hospitals post on their own sites, gathered every few minutes);
  - Ontario's general hospital locations (data.ontario.ca), already loaded as raw_on_hospitals: the street addresses.
Each name is matched to an address by its words (rare words count more), checked by hand where the match is weak
(MATCH below), and given map coordinates from OpenStreetMap's Nominatim (cached in geo_cache, one request a second).

Run when hospitals open, close or rename (rarely):  python -I build_er_sites.py
The live and monthly numbers themselves are fetched by the site (portal/er_live.py), not here.
"""
from __future__ import annotations

import json
import math
import re
import sqlite3
import sys
import time
import urllib.parse
import urllib.request
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DB = ROOT / "data" / "city_resources.db"
OUT = ROOT / "portal" / "er_sites.json"
UA = "city-resources-research/0.2 (Toronto help directory; one-off lookup of Ontario hospital addresses)"
OH_URL = "https://drivepublic.hqontario.ca/Report/GetTopHospitalsEDCombined?ResultType=PIA&org_ID=-354&fieldName=LOS_mean&lang=en"
ERC_URL = "https://ercompass.ca/api/current?province=ON"

# names whose words do not find their address on their own (checked by hand against the hospital list):
# a pattern in the name -> (words of the corporation, words of the site) in raw_on_hospitals
MATCH = [
    (r"Southampton", "Brightshores", "Saugeen Shores"), (r"Quinte Health - Picton", "Quinte", "Prince Edward County"),
    (r"Quinte Health - Bancroft", "Quinte", "North Hastings"), (r"Matthews Memorial", "North Shore", "Richards Landing"),
    (r"Scar\.Gen|Scarborough General", "Scarborough Health", "General Site"), (r"St\.? Catharines", "Niagara Health", "Marotta"),
    (r"Mount Forest", "North Wellington", "Louise Marshall"), (r"Georgian Bay General|Huronia District", "Georgian Bay", "Main Site"),
    (r"Sunnybrook", "Sunnybrook", "Bayview"), (r"Health Sciences North|Laurentian|Ramsey Lake", "Health Sciences North", "Ramsey Lake"),
    (r"Grand River Hospital|WRHN-Midtown", "Waterloo Regional", "Midtown"), (r"St\.? Mary's General|WRHN-Queen", "Waterloo Regional", "Queen"),
    (r"Branson|North York General Hospital - Finch", "North York General", "Finch Site"),
    (r"North York General Hospital$|North York General Hospital - General", "North York General", "General Site"),
    (r"Ouellette", "Windsor Regional", "Ouellete"), (r"Southlake", "Southlake", "Newmarket"),
    (r"McCausland", "North of Superior", "McCausland"), (r"Wilson Memorial General", "North of Superior", "Wilson Memorial"),
    (r"St\.? Joseph's Health Care System-Hamilton|St\.? Joseph's Healthcare Hamilton|St\.? Joseph's Hamilton", "Hamilton", "Charlton"),
    (r"St\.? Joseph's Health Care,? London|St\.? Joseph's Hospital London", "London", "St. Joseph's Hospital"),
    (r"Niagara-on-the-Lake", None, None),  # no emergency department there now: listed, but no address to match
    (r"University Health Network-General|Toronto General", "University Health Network", "Toronto General"),
    (r"University Health Network-Western|Toronto Western", "University Health Network", "Toronto Western"),
    (r"Perth and Smiths Falls", "Perth And Smiths Falls", "Smith Falls"),
    (r"Uxbridge", "Oak Valley", "Uxbridge"), (r"Markham Stouffville|Markham-Stouffville", "Oak Valley", "Markham-Stouffville"),
]

# emergency departments that Ontario Health's monthly report leaves out and that post no wait: shown anyway
KNOWN_ED = {"Mount Sinai Hospital", "Queensway Carleton Hospital"}
# where the geocoder finds nothing: the hospital's point in Statistics Canada's Open Database of Healthcare Facilities
# (raw_health_odhf; looked up 2026-12-08). Weeneebayko (Moose Factory) has none there: its emergency department
# entrance as mapped in OpenStreetMap (19 Hospital Drive; looked up by name 2026-12-08).
ODHF_POINTS = {"Weeneebayko General Hospital": (51.2503482, -80.6173727),
               "Brockville General Hospital": (44.597394, -75.681314),  # 75 Charles St
               "Chesley Hospital": (44.298492, -81.093232),
               "The Lady Minto Hospital": (49.070779, -81.021531),
               "Niagara-on-the-Lake Hospital": (43.2532233, -79.0661169),
               "Perth and Smiths Falls District Hospital": (44.906447, -76.139754),  # 60 Cornelia St W, Smiths Falls
               "St. Mary's Memorial Hospital": (43.2589986, -81.1518984),
               "Welland Hospital": (42.9798733, -79.2485612)}

# the hospitals' own live wait pages, and the ones the site reads directly (first party) rather than through ER Compass
FIRST_PARTY = {
    "Mississauga Hospital": ("thp:MH", "https://www.thp.ca/emergency/A/visit.html"),
    "Credit Valley Hospital": ("thp:CVH", "https://www.thp.ca/emergency/A/visit.html"),
    "Queensway Health Centre": ("thp:QHC", "https://www.thp.ca/emergency/A/visit.html"),
    "Georgetown Hospital": ("halton:georgetown", "https://www.haltonhealthcare.on.ca/emergency-department"),
    "Milton District Hospital": ("halton:milton", "https://www.haltonhealthcare.on.ca/emergency-department"),
    "Oakville Trafalgar Memorial Hospital": ("halton:oakville", "https://www.haltonhealthcare.on.ca/emergency-department"),
    "University Hospital": ("lhsc:University Hospital", "https://www.lhsc.on.ca/adult-ed/emergency-department-wait-times"),
    "Victoria Hospital": ("lhsc:Victoria Hospital", "https://www.lhsc.on.ca/adult-ed/emergency-department-wait-times"),
    "Toronto General Hospital": ("uhn:TG", "https://uhn.ca/PatientsFamilies/Visit_UHN/Emergency/Pages/ED_wait_times.aspx"),
    "Toronto Western Hospital": ("uhn:TW", "https://uhn.ca/PatientsFamilies/Visit_UHN/Emergency/Pages/ED_wait_times.aspx"),
    "Midtown": ("wrhn:midtown", "https://www.wrhn.ca/healthcare-services/emergency-departments"),
    "Queen's Boulevard": ("wrhn:queens", "https://www.wrhn.ca/healthcare-services/emergency-departments"),
    "Hamilton General Hospital": ("ham:HHS/General", "https://www.hamiltonemergencywaittimes.ca/"),
    "Juravinski Hospital and Cancer Centre": ("ham:HHS/Juravinski", "https://www.hamiltonemergencywaittimes.ca/"),
    "McMaster Children's Hospital": ("ham:HHS/MUMC", "https://www.hamiltonemergencywaittimes.ca/"),
    "West End Clinic": ("ham:HHS/UCC", "https://www.hamiltonemergencywaittimes.ca/"),
    "West Lincoln Memorial Hospital (Grimsby)": ("ham:HHS/WestLincoln", "https://www.hamiltonemergencywaittimes.ca/"),
    "Charlton Campus": ("ham:SJHH/ED", "https://www.hamiltonemergencywaittimes.ca/"),
    "King Campus": ("ham:SJHH/UCC", "https://www.hamiltonemergencywaittimes.ca/"),
    "Brampton Civic Hospital": ("osler:BCH", "https://www.williamoslerhs.ca/areas-of-care/emergency-and-urgent-care/emergency-and-urgent-care-wait-times/"),
    "Etobicoke General Hospital": ("osler:EGH", "https://www.williamoslerhs.ca/areas-of-care/emergency-and-urgent-care/emergency-and-urgent-care-wait-times/"),
    "Northumberland Hills Hospital": ("nhh:ED", "https://nhh.ca/patients/wait-times"),
    "Peel Memorial Centre for Integrated Health and Wellness": ("osler:PMC","https://www.williamoslerhs.ca/areas-of-care/emergency-and-urgent-care/emergency-and-urgent-care-wait-times/"),
}
# post a wait, but ask people to agree first that it will not be used to choose another emergency department:
# linked, not shown (ask the hospital before showing it)
TERMS_FIRST = {"Collingwood General And Marine Hospital": "https://cgmh.on.ca/emergency-wait-times.php",
               "Georgian Bay General Hospital": "https://gbgh.on.ca/programs-and-services/emergency-department/wait-times-clock/"}
WAIT_PAGE = {  # posted live, but only in a dashboard the site cannot read: link to it
    "University Health Network": "https://uhn.ca/PatientsFamilies/Visit_UHN/Emergency/Pages/ED_wait_times.aspx",
    "William Osler Health System": "https://www.williamoslerhs.ca/areas-of-care/emergency-and-urgent-care/emergency-and-urgent-care-wait-times/",
    "Sunnybrook Health Sciences Centre": "https://sunnybrook.ca/ed-wait-times/",
    "Hamilton Health Sciences": "https://www.hamiltonemergencywaittimes.ca/",
    "St. Joseph's Healthcare Hamilton": "https://www.hamiltonemergencywaittimes.ca/",
    "London Health Sciences Centre": "https://www.lhsc.on.ca/patients-visitors/wait-times",
    "Halton Healthcare": "https://www.haltonhealthcare.on.ca/emergency-department",
    "Trillium Health Partners": "https://www.thp.ca/emergency/A/visit.html",
    "Northumberland Hills Hospital": "https://nhh.ca/patients/wait-times",
    "Cambridge Memorial Hospital": "https://www.cmh.org/services/emergency-department/wait-time-clock",
    "Timmins And District": "https://tadh.com/er-wait-times/",
    "Waterloo Regional Health Network": "https://www.wrhn.ca/healthcare-services/emergency-departments",
}

ABBR = [(r"\bst\.?\s", "saint "), (r"\bste\.?\s", "sainte "), (r"\btor\.", "toronto "), (r"\bhlth\b", "health"), (r"\bntwrk\b", "network"),
        (r"\bhosp\b", "hospital"), (r"\bgen\b\.?", "general"), (r"\bscar\.", "scarborough "), (r"\bcorp\b", "corporation"),
        (r"\bboulvard\b", "boulevard"), (r"\bwrhn\b", "waterloo regional health network"), (r"\broad\b", "roads"),
        (r"\bhôpital\b|\bhopital\b", "hospital"), (r"\bgénéral\b", "general"), (r"\bdu\b|\bde\b|\bd'", " "), (r"\bctr\b", "centre"),
        (r"\bmem\b", "memorial"), (r"\bdist\b", "district"), (r"'s\b", "s")]
STOP = {"the", "of", "and", "inc", "site", "campus", "corporation", "corp", "services", "service", "system", "health", "hospital", "centre",
        "center", "care", "general", "sciences", "network", "district", "memorial", "regional", "area", "healthcare", "division"}


def words(s):
    s = " " + (s or "").lower().replace("’", "'") + " "
    for a, b in ABBR:
        s = re.sub(a, b, s)
    return [w for w in re.findall(r"[a-z]+", s) if len(w) > 1]


def get(url, timeout=40):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def geocode(con, address):
    con.execute("CREATE TABLE IF NOT EXISTS geo_cache(query TEXT PRIMARY KEY, latitude REAL, longitude REAL, "
                "display TEXT, status TEXT, fetched_at TEXT)")
    q = re.sub(r"\s+", " ", address.replace("\xa0", " ")).strip()
    hit = con.execute("select latitude, longitude, status from geo_cache where query=?", (q,)).fetchone()
    if hit:
        return (hit[0], hit[1]) if hit[2] == "found" else None
    time.sleep(1.1)
    url = "https://nominatim.openstreetmap.org/search?" + urllib.parse.urlencode(
        {"q": q, "format": "jsonv2", "limit": 1, "countrycodes": "ca"})
    try:
        res = get(url)
    except Exception as e:  # noqa: BLE001
        print("  geocode failed:", q, e)
        return None
    if not res:  # try without the postal code, which Nominatim often lacks
        time.sleep(1.1)
        res = get("https://nominatim.openstreetmap.org/search?" + urllib.parse.urlencode(
            {"q": re.sub(r"\s*[A-Z]\d[A-Z]\s?\d[A-Z]\d\s*$", "", q), "format": "jsonv2", "limit": 1, "countrycodes": "ca"}))
    row = (q, float(res[0]["lat"]), float(res[0]["lon"]), res[0].get("display_name"), "found") if res else (q, None, None, None, "none")
    con.execute("insert or replace into geo_cache values (?,?,?,?,?,datetime('now'))", row)
    con.commit()
    return (row[1], row[2]) if res else None


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    con = sqlite3.connect(DB)
    hosp = [dict(zip(("region", "city", "corp", "group", "site", "address"), r)) for r in
            con.execute("select health_region, city, corporation, \"group\", hospital_site, address from raw_on_hospitals")]
    for i, h in enumerate(hosp):
        h["i"] = i
        h["w"] = set(words(f"{h['corp']} {h['site']}")) - STOP
        h["sw"] = set(words(h["site"])) - STOP
    df = Counter(w for h in hosp for w in h["w"])
    idf = lambda w: math.log((len(hosp) + 1) / (df.get(w, 0) + 1)) + 1

    def match(name, city=None):
        t = set(words(name)) - STOP
        for pat, corp, site in MATCH:
            if re.search(pat, name, re.I):
                if corp is None:
                    return 0, None
                flat = lambda t: " ".join(words(t))
                cand = [h for h in hosp if flat(corp) in flat(h["corp"]) and flat(site) in flat(h["site"])]
                if len(cand) != 1:
                    raise SystemExit(f"MATCH {pat!r} finds {len(cand)} hospital sites")
                return 1.0, cand[0]
        best = (0, None)
        for h in hosp:
            u = h["w"]
            if not t or not u:
                continue
            s = sum(idf(w) for w in t & u) / sum(idf(w) for w in t | u)
            s += 0.25 * (len(t & h["sw"]) > 0)
            if city and h["city"] and words(city) == words(h["city"]):
                s += 0.3
            best = max(best, (s, h), key=lambda x: x[0])
        return best

    oh = [x for x in get(OH_URL) if x["SNum"] != -354]
    erc = get(ERC_URL)["hospitals"]
    period = next(iter({x["Key"] for x in oh}), "")
    print(f"Ontario Health {period}: {len(oh)} sites; ER Compass: {len(erc)}")
    sites, weak = {}, []
    for x in oh:
        s, h = match(x["Name"])
        if s < 0.55:
            weak.append(("OH", x["Name"], s, h))
        if h is None or s < 0.35:
            continue
        v = sites.setdefault(h["i"], {"h": h})
        if "oh" in v:
            print(f"  two official names for {h['site']}: {v['oh']['name']!r} ({v['oh']['score']}) and {x['Name']!r} ({s:.2f})")
            if v["oh"]["score"] >= s:
                continue
        v["oh"] = {"snum": x["SNum"], "name": x["Name"], "score": round(s, 2)}
    for x in erc:
        s, h = max(match(x["display_name"], x.get("city")), match(x["hospital"], x.get("city")), key=lambda m: m[0])
        if s < 0.7:
            weak.append(("ERC", f"{x['display_name']} / {x['hospital']} / {x.get('city')}", s, h))
        if h is None or s < 0.45:
            sites[("erc", x["hospital"])] = {"h": None, "erc": x}
            continue
        v = sites.setdefault(h["i"], {"h": h})
        if "erc" in v:
            print(f"  two live-list names for {h['site']}: {v['erc']['hospital']!r} and {x['hospital']!r}")
            sites[("erc", x["hospital"])] = {"h": None, "erc": x}
            continue
        v["erc"] = x
    for kind, n, s, h in sorted(weak, key=lambda w: w[2]):
        print(f"  weak {kind} {s:.2f} {n!r} -> {h and (h['corp'] + ' | ' + h['site'] + ' | ' + h['city'])!r}")

    out = []
    for key, v in sites.items():
        h, e, o = v.get("h"), v.get("erc"), v.get("oh")
        # the hospital list's own site name, unless it is only 'General Site' or 'Jane Street Site'; then the live list's
        site = re.sub(r"\s+", " ", (h or {}).get("site", "").replace("\xa0", " ")).strip()
        site = site.replace("’", "'")
        generic = not site or re.fullmatch(r"(?i)(?:[\w' ]+ )?(?:site|campus)|main site|university centre", site)
        if site == "West End Clinic":
            site = "West End Urgent Care Centre"
        if h and "Waterloo Regional" in h["corp"]:
            site, generic = f"WRHN @ {site}", False
        if h and not generic:
            name = site
        elif e and e.get("display_name"):
            name = e["display_name"]
        elif h and site in ("General Site", "Main Site") and re.search(r"(?i)hospital", h["corp"]):
            name = re.sub(r"\s+", " ", h["corp"]).strip()
        elif h:
            name = f"{re.sub(r'\s+', ' ', h['corp']).strip()} ({site})"
        else:
            name = o["name"]
        name = re.sub(r"\s*\((?:UHN|Niagara Health|Trillium|LHSC, London|Corporate Headquarters)\)", "", name).strip()
        name = re.sub(r"^the ", "The ", re.sub(r"^(.*?)\s*\(The\)$", r"The \1", name))
        city = (e or {}).get("city") or (h and h["city"]) or ""
        addr = h["address"].replace("\xa0", " ") if h else ""
        ll = geocode(con, addr) if addr else None
        if not ll and h:
            ll = geocode(con, f"{h['site']}, {h['city'].strip()}, Ontario") or geocode(con, f"{h['corp']}, {h['city'].strip()}, Ontario")
        ll = ll or ODHF_POINTS.get(name)
        corp = h["corp"] if h else ""
        raw_site = re.sub(r"\s+", " ", (h or {}).get("site", "").replace(" ", " ").replace("’", "'")).strip()
        fp = FIRST_PARTY.get(raw_site) or FIRST_PARTY.get(name)
        terms = next((u for k, u in TERMS_FIRST.items() if k.lower() in name.lower()), None)
        page = (fp and fp[1]) or terms or next((u for k, u in WAIT_PAGE.items() if k.lower() in f"{corp} {name}".lower()), None)
        out.append({
            "id": re.sub(r"[^a-z0-9]+", "-", f"{name} {city}".lower()).strip("-"),
            "name": name, "corp": corp, "city": city, "address": re.sub(r",?\s*ON\s+[A-Z]\d[A-Z]\s?\d[A-Z]\d\s*$", "", addr),
            "lat": ll and round(ll[0], 6), "lon": ll and round(ll[1], 6),
            "known": name in KNOWN_ED,
            "kind": "urgent" if (e and e.get("kind") == "urgent") or re.search(r"urgent care", name, re.I) else "er",
            "kids": bool(e and e.get("pediatric")) or bool(re.search(r"children|sick children|cheo|mcmaster children", name, re.I)),
            "oh": o and o["snum"], "oh_name": o and o["name"], "erc": e and e["hospital"],
            "live": fp and fp[0], "wait_page": page, "terms_first": bool(terms),
        })
    used = {s["oh"] for s in out}
    for x in oh:
        if x["SNum"] not in used:
            print("  official site with no place:", x["Name"])
    out.sort(key=lambda s: (s["city"], s["name"]))
    OUT.write_text(json.dumps({"built": time.strftime("%Y-%m-%d"), "official_period": period, "sites": out},
                              ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{len(out)} sites -> {OUT.name}; with coordinates {sum(1 for s in out if s['lat'])}; "
          f"official {sum(1 for s in out if s['oh'])}, live list {sum(1 for s in out if s['erc'])}, read directly {sum(1 for s in out if s['live'])}")


if __name__ == "__main__":
    main()
