"""Emergency department waits for Ontario, kept fresh by the site itself (a background thread in serve.py).

Live waits, every 15 minutes:
  - first party: the hospital's own site, read directly (Trillium Health Partners' wait-time service; the Halton
    Healthcare and London Health Sciences Centre wait pages);
  - otherwise ER Compass (ercompass.ca/api/current), which gathers the waits hospitals post on their own sites.
    Its public data is licensed CC BY-NC 4.0: free for non-commercial use with credit, which the page gives.
Official monthly figures, once a day: Ontario Health's "Time spent in emergency departments" (drivepublic.hqontario.ca),
the same data its public report page shows, by hospital site.

Every number keeps where it came from and when; a live wait older than MAX_AGE is not shown.
Sites (names, addresses, which source is which) come from er_sites.json, built by build_er_sites.py.
"""
from __future__ import annotations

import datetime as dt
import html
import json
import os
import re
import sqlite3
import statistics
import threading
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
UA = "TorontoHelpDirectory/0.3 (free, non-commercial community help directory; emergency wait times shown with credit)"
LIVE_EVERY = 15 * 60
OFFICIAL_EVERY = 24 * 3600
MAX_AGE = dt.timedelta(hours=3)
ERC = "https://ercompass.ca/api/current?province=ON"
OH = "https://drivepublic.hqontario.ca/Report/GetTopHospitalsEDCombined?ResultType={}&org_ID=-354&fieldName=LOS_mean&lang=en"
# hospitals that ask that their live wait not be republished: their own page is linked instead
LINK_ONLY = {"Sunnybrook Health Sciences Centre"}  # and every site marked terms_first in er_sites.json

# every live wait read is kept (not in the main database, which is replaced at each sync), so a card can say what
# the wait usually is at this time of day once there are enough days of it
HISTORY = Path(os.environ.get("ER_HISTORY_DB") or HERE.parent / "data" / "er_history.db")
KEEP_DAYS = 120
MIN_DAYS = 3  # an hour of the day needs waits from at least this many days before 'usually' is said

_lock = threading.Lock()
STATE = {"live": {}, "official": {}, "period": None, "live_at": None, "official_at": None, "errors": {}, "usual": {}}


def history_db():
    con = sqlite3.connect(HISTORY, timeout=30)
    con.execute("CREATE TABLE IF NOT EXISTS waits(site TEXT, at TEXT, minutes INTEGER, source TEXT, waiting INTEGER, "
                "PRIMARY KEY(site, at))")
    return con


def site_wait(s, live):
    """the live wait shown for a site (its own hospital's reading first), or None"""
    if s["name"] in LINK_ONLY or s.get("terms_first"):
        return None
    return (s.get("live") and live.get(s["live"])) or (s.get("erc") and live.get(f"erc:{s['erc']}"))


def record(live):
    """keep each new reading; one row per site and posted time, so a wait read twice is kept once"""
    rows = []
    for s in sites():
        w = site_wait(s, live)
        if w and w.get("as_of"):
            rows.append((s["id"], w["as_of"].strftime("%Y-%m-%dT%H:%M"), int(w["minutes"]), w["source"], w.get("waiting")))
    con = history_db()
    with con:
        con.executemany("INSERT OR IGNORE INTO waits VALUES (?,?,?,?,?)", rows)
        con.execute("DELETE FROM waits WHERE at < ?", ((now() - dt.timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%dT%H:%M"),))
    con.close()


def usual():
    """site -> {local hour: (median minutes, days)} over the last four weeks, for hours seen on MIN_DAYS days or more"""
    from zoneinfo import ZoneInfo
    tz = ZoneInfo("America/Toronto")
    since = (now() - dt.timedelta(days=28)).strftime("%Y-%m-%dT%H:%M")
    con = history_db()
    rows = con.execute("SELECT site, at, minutes FROM waits WHERE at >= ?", (since,)).fetchall()
    con.close()
    by = {}
    for site, at, minutes in rows:
        t = dt.datetime.fromisoformat(at).replace(tzinfo=dt.timezone.utc).astimezone(tz)
        by.setdefault(site, {}).setdefault(t.hour, {}).setdefault(t.date(), []).append(minutes)
    out = {}
    for site, hours in by.items():
        for h, days in hours.items():
            if len(days) >= MIN_DAYS:
                out.setdefault(site, {})[h] = (round(statistics.median(statistics.median(v) for v in days.values())), len(days))
    return out


def sites():
    try:
        return json.loads((HERE / "er_sites.json").read_text(encoding="utf-8"))["sites"]
    except FileNotFoundError:
        return []


def now():
    return dt.datetime.now(dt.timezone.utc)


def fetch(url, as_json=True, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json" if as_json else "text/html"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read().decode("utf-8", "replace")
    return json.loads(body) if as_json else body


def text_of(page):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<script.*?</script>|<style.*?</style>|<[^>]+>", " ", page, flags=re.S)))


def toronto_time(hm, ampm=None, day=None):
    """'10:30', 'pm' -> today's (or the given day's) time in Toronto, as UTC"""
    from zoneinfo import ZoneInfo
    tz = ZoneInfo("America/Toronto")
    h, m = (int(x) for x in hm.split(":"))
    if ampm:
        h = h % 12 + (12 if ampm.lower().startswith("p") else 0)
    base = day or dt.datetime.now(tz)
    t = base.replace(hour=h, minute=m, second=0, microsecond=0)
    if t > dt.datetime.now(tz) + dt.timedelta(minutes=5):  # a time later than now was yesterday's
        t -= dt.timedelta(days=1)
    return t.astimezone(dt.timezone.utc)


# ---------- first party ----------

def thp():
    out = {}
    for code in ("MH", "CVH", "QHC"):
        d = fetch(f"https://edwt-prd.thp.ca/waittimes/stats/{code}")
        if d.get("averageTimeToSeeDoctor80th") is None or not d.get("lastUpdated"):
            continue
        out[f"thp:{code}"] = {"minutes": round(float(d["averageTimeToSeeDoctor80th"]) * 60),
                              "measure": "8 in 10 patients see a doctor within this time",
                              "waiting": d.get("patientsWaitingToSeeDoctor"),
                              "as_of": dt.datetime.fromisoformat(d["lastUpdated"][:26] + d["lastUpdated"][-6:]).astimezone(dt.timezone.utc)}
    return out


def halton():
    t = text_of(fetch("https://www.haltonhealthcare.on.ca/emergency-department", as_json=False))
    m = re.search(r"Last Updated:\s*([A-Z][a-z]{2}) (\d{1,2}), (\d{1,2}:\d{2}) ([AP]M)", t)
    if not m:
        return {}
    from zoneinfo import ZoneInfo
    tz = ZoneInfo("America/Toronto")
    today = dt.datetime.now(tz)
    day = dt.datetime.strptime(f"{m.group(1)} {m.group(2)} {today.year}", "%b %d %Y").replace(tzinfo=tz)
    if day.date() > today.date():
        day = day.replace(year=today.year - 1)
    as_of = toronto_time(m.group(3), m.group(4), day)
    out = {}
    for site in ("georgetown", "milton", "oakville"):
        w = re.search(rf"{site}\s+(\d+)\s*Hour\(s\)\s*and\s*(\d+)\s*Minute\(s\)", t, re.I)
        if w:
            out[f"halton:{site}"] = {"minutes": int(w.group(1)) * 60 + int(w.group(2)),
                                     "measure": "estimated wait to see a doctor", "as_of": as_of}
    return out


def lhsc():
    t = text_of(fetch("https://www.lhsc.on.ca/adult-ed/emergency-department-wait-times", as_json=False))
    out = {}
    for site in ("University Hospital", "Victoria Hospital"):
        w = re.search(rf"{site} Emergency Department Current wait time:\s*(\d+(?:\.\d+)?)\s*Hours?(?:\s*(?:and)?\s*(\d+)\s*Minutes?)?"
                      rf".*?Last updated:\s*(\d{{1,2}}:\d{{2}})\s*([ap])\.?m", t, re.I)
        if w:
            out[f"lhsc:{site}"] = {"minutes": round(float(w.group(1)) * 60) + int(w.group(2) or 0),
                                   "measure": "current wait to see a doctor", "as_of": toronto_time(w.group(3), w.group(4))}
    return out


def local(naive):
    """a Toronto wall-clock time with no zone (as these systems send it) -> UTC"""
    from zoneinfo import ZoneInfo
    return naive.replace(tzinfo=ZoneInfo("America/Toronto")).astimezone(dt.timezone.utc)


def wrhn():
    out = {}
    for k in ("midtown", "queens"):
        d = fetch(f"https://www.wrhn.ca/wp-content/themes/wrhn-v2-theme/assets/data/current-emergency-waits-{k}.json")
        if str(d.get("arrival-to-md", "")).isdigit():
            out[f"wrhn:{k}"] = {"minutes": int(d["arrival-to-md"]), "measure": "time from arriving to seeing a doctor",
                                "waiting": int(d["patients-waiting"]) if str(d.get("patients-waiting", "")).isdigit() else None,
                                "as_of": local(dt.datetime.strptime(d["date-created"], "%d-%m-%Y %H:%M:%S"))}
    return out


def hamilton():
    """Hamilton Health Sciences and St. Joseph's Healthcare Hamilton share one wait-time service"""
    base = "https://waittimes.stjoes.ca/api/ExternalEmergencyWaitTimes/"
    out = {}
    for org, sites_ in fetch(base + "GetOrganizationsAndSites?languageCode=en").items():
        for site in sites_:
            d = fetch(base + f"GetWaitTime?organization={org}&site={site}&languageCode=en")
            w = d.get("currentSixHourAverageWaitTime") or {}
            if not d.get("currentlyOpen") or w.get("averageMinutes") is None or w["averageMinutes"] < 0:
                continue  # an urgent care centre that is closed now shows no wait
            out[f"ham:{org}/{site}"] = {"minutes": int(w["averageMinutes"]), "measure": "average wait to see a doctor over the last 6 hours",
                                        "as_of": local(dt.datetime.fromisoformat(w["asOf"][:19]))}
    return out


UHN_REPORT = ("https://app.powerbi.com/view?r=eyJrIjoiYjdmYTA2ZGEtZjIyOS00MzZhLThjMzQtNmIxYjgyODA3NmI2IiwidCI6"
              "ImQ5MGRjZTA1LTA2M2QtNDE0Zi1hZWZlLWMyOTJmZjE4ZDhiMCJ9")


def uhn():
    """University Health Network posts its waits only in a public Power BI report: read its cards"""
    import pbi
    cards = pbi.cards(UHN_REPORT)
    out = {}
    for code, other in (("TG", "TW"), ("TW", "TG")):
        wait = next((v for v, lits, sel in cards.values() if sel and "80th percentile" in sel and f"not {other}-EMERGENCY" in lits), None)
        waiting = next((v for v, lits, sel in cards.values() if sel and "Patients Waiting" in sel and f"{code}-EMERGENCY" in lits), None)
        at = next((v for v, lits, sel in cards.values() if sel and "RefreshTime" in sel and f"{code}-EMERGENCY" in lits), None)
        m = re.fullmatch(r"(\d+):(\d\d)", str(wait or ""))
        if not m or not at:
            continue
        out[f"uhn:{code}"] = {"minutes": int(m.group(1)) * 60 + int(m.group(2)), "measure": "8 in 10 patients see a doctor within this time",
                              "waiting": waiting, "as_of": local(dt.datetime(1970, 1, 1) + dt.timedelta(milliseconds=int(at)))}
    return out


OSLER_REPORT = ("https://app.powerbi.com/view?r=eyJrIjoiMTJjNDljOTQtYjdhYi00ZmQ4LThkODAtNmMxOTAyMWM4NmM3IiwidCI6"
                "ImRiMWU2ZDE2LTIzMWYtNDllZC1hYTUzLWNjZTk4YjViYTAyYiJ9")


def osler():
    """William Osler posts its waits only in a public Power BI report whose cards need the page's own selections;
    the table behind them gives each site's wait in hours. Osler's page: the time from triage until you see a
    doctor that 8 in 10 patients wait within (80th percentile), refreshed every 30 minutes."""
    import pbi
    rows = pbi.table(OSLER_REPORT, "ED Wait TIme based on Last 3 hour Ref - External",
                     ["Hospital", "Category", "CurrentHour", "Live Wait Time", "Total"])
    out = {}
    for r in rows:  # 'Total' is the clock's 'Patients Waiting To Be Seen' (42 on both on 2026-12-08 at 12:31)
        if r["Hospital"] in ("BCH", "EGH", "PMC") and isinstance(r["Live Wait Time"], (int, float)) and r["CurrentHour"] is not None:
            out[f"osler:{r['Hospital']}"] = {"minutes": round(float(r["Live Wait Time"]) * 60),
                                             "waiting": r.get("Total"),
                                             "measure": "8 in 10 patients see a doctor within this time, from triage",
                                             "as_of": toronto_time(f"{int(r['CurrentHour'])}:00")}
    return out


NHH_REPORT = ("https://app.fabric.microsoft.com/view?r=eyJrIjoiZmE3MzVlY2YtZWM0Yi00NjhlLWI2NTgtNzYxOWZmODdlZDM5IiwidCI6"
              "ImRkMjMyMTRkLTYyNDItNDFhZi1iOTBlLTlmMDI5NTdlYmRiOCJ9")


def nhh():
    """Northumberland Hills Hospital's public dashboard (Power BI): the 'Estimated Wait Time to See a Provider' it
    shows is the measure 'Combined TAT', in minutes; its FAQ: the time 4 in 5 patients wait to be triaged,
    registered and assessed by a doctor or nurse practitioner (80th percentile)"""
    import pbi
    m = pbi.measures(NHH_REPORT, "Measures Table", ["Combined TAT", "Patients Waiting for PIA", "Refresh Time"])
    if not isinstance(m.get("Combined TAT"), (int, float)) or not m.get("Refresh Time"):
        return {}
    return {"nhh:ED": {"minutes": round(float(m["Combined TAT"])), "waiting": m.get("Patients Waiting for PIA"),
                       "measure": "8 in 10 patients are assessed by a doctor or nurse practitioner within this time",
                       "as_of": local(dt.datetime(1970, 1, 1) + dt.timedelta(milliseconds=int(m["Refresh Time"])))}}


FIRST_PARTY = {"thp": thp, "halton": halton, "lhsc": lhsc, "wrhn": wrhn, "ham": hamilton, "uhn": uhn, "osler": osler,
               "nhh": nhh}


# ---------- ER Compass ----------

def ercompass():
    d = fetch(ERC)
    out = {}
    for h in d.get("hospitals", []):
        mins = h.get("wait_minutes")
        if mins is None or mins < 0 or (h.get("wait_quality") or {}).get("label") == "frozen" or (h.get("wait_stale_hours") or 0) > 3:
            continue
        as_of = None
        for k in ("as_of", "fetched_at"):
            try:
                as_of = dt.datetime.fromisoformat(re.sub(r"(\.\d{6})\d+", r"\1", str(h.get(k))).replace("Z", "+00:00")).astimezone(dt.timezone.utc)
                break
            except (TypeError, ValueError):
                continue
        out[h["hospital"]] = {"minutes": round(mins), "measure": "the hospital's posted wait estimate", "as_of": as_of,
                              "kids": h.get("pediatric")}
    return out


# ---------- refresh ----------

def refresh_live():
    live, errors = {}, {}
    for name, fn in FIRST_PARTY.items():
        try:
            for k, v in fn().items():
                live[k] = dict(v, source="hospital")
        except Exception as e:  # noqa: BLE001  one hospital's page changing must not stop the others
            errors[name] = f"{type(e).__name__}: {e}"[:200]
    try:
        for k, v in ercompass().items():
            live[f"erc:{k}"] = dict(v, source="ercompass")
    except Exception as e:  # noqa: BLE001
        errors["ercompass"] = f"{type(e).__name__}: {e}"[:200]
    try:
        record(live)
        hist = usual()
    except Exception as e:  # noqa: BLE001  history is extra: the live waits are shown without it
        errors["history"] = f"{type(e).__name__}: {e}"[:200]
        hist = STATE["usual"]
    with _lock:
        STATE["live"], STATE["live_at"], STATE["usual"] = live, now(), hist
        STATE["errors"] = {k: v for k, v in STATE["errors"].items() if k.startswith("official")} | errors


def refresh_official():
    off, period = {}, None
    try:
        for kind in ("PIA", "L"):  # time to see a doctor; total time for low-urgency patients who went home
            for x in fetch(OH.format(kind), timeout=60):
                if x.get("SNum") == -354:
                    off.setdefault("ontario", {})[kind] = x.get("LOS_mean")
                else:
                    off.setdefault(x["SNum"], {})[kind] = x.get("LOS_mean")
                period = x.get("Key") or period
    except Exception as e:  # noqa: BLE001
        with _lock:
            STATE["errors"]["official"] = f"{type(e).__name__}: {e}"[:200]
        return
    with _lock:
        STATE["official"], STATE["period"], STATE["official_at"] = off, period, now()
        STATE["errors"].pop("official", None)


def loop():
    last_official = 0
    while True:
        if time.time() - last_official > OFFICIAL_EVERY or not STATE["official"]:
            refresh_official()
            last_official = time.time()
        refresh_live()
        time.sleep(LIVE_EVERY)


def start():
    threading.Thread(target=loop, daemon=True, name="er-waits").start()


def pattern(hours):
    """what the history says: the usual wait at this hour, and the hour it is usually shortest"""
    if not hours:
        return None
    from zoneinfo import ZoneInfo
    h = dt.datetime.now(ZoneInfo("America/Toronto")).hour
    here = hours.get(h)
    low = min(hours.items(), key=lambda kv: kv[1][0]) if len(hours) >= 12 else None  # only with most of the day seen
    return {"now_minutes": here and here[0], "now_days": here and here[1],
            "shortest_hour": low and low[0], "shortest_minutes": low and low[1][0]}


def period_label(key):
    try:
        return dt.date(int(key[:4]), int(key[4:6]), 1).strftime("%B %Y")
    except (TypeError, ValueError):
        return None


def report():
    """every site with its live wait (if any, and recent) and its official monthly figures"""
    with _lock:
        live, off, period, hist = dict(STATE["live"]), dict(STATE["official"]), STATE["period"], dict(STATE["usual"])
        live_at, errors = STATE["live_at"], dict(STATE["errors"])
    t = now()
    out = []
    for s in sites():
        link_only = s["name"] in LINK_ONLY or s.get("terms_first")
        w = site_wait(s, live)
        if w and w.get("as_of") and t - w["as_of"] > MAX_AGE:
            w = None
        o = off.get(s.get("oh")) or {}
        if not (s.get("oh") or s.get("live") or s.get("known") or w):
            continue  # on the live list once, but no emergency department reported, posted or known there now
        out.append({
            "id": s["id"], "name": s["name"], "city": s["city"], "address": s["address"], "lat": s["lat"], "lon": s["lon"],
            "kind": s["kind"], "kids": s["kids"], "wait_page": s.get("wait_page"),
            "live": w and {"minutes": w["minutes"], "measure": w["measure"], "source": w["source"],
                           "as_of": w["as_of"] and w["as_of"].isoformat(), "waiting": w.get("waiting")},
            "link_only": bool(link_only),
            "usual": pattern(hist.get(s["id"])),
            "official": o and {"see_doctor_h": o.get("PIA"), "low_urgency_total_h": o.get("L")},
        })
    return {"sites": out, "period": period_label(period), "ontario": off.get("ontario"),
            "live_at": live_at and live_at.isoformat(), "errors": errors}
