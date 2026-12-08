"""Item 1: fill missing hours from agencies' own public websites.

For Toronto services that have a website but no hours, fetch the homepage (and a contact/hours page
if one is linked), respecting robots.txt, and extract lines that look like opening hours.
Results go to the `web_hours` table and are merged by normalize.py as hours_source='agency website (auto)'.
Extracted text is a hint for staff to verify, not a confirmed schedule.

Run after normalize.py:  python -I enrich_hours.py && python -I normalize.py
"""
from __future__ import annotations

import datetime as dt
import html
import re
import sqlite3
import sys
import time
import urllib.parse
import urllib.request
import urllib.robotparser
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DB = ROOT / "data" / "city_resources.db"
UA = "Mozilla/5.0 (compatible; city-resources-research/0.2; reads public agency pages, respects robots.txt)"
DAY = re.compile(r"(?i)\b(mon|tues?|wed|thur?s?|fri|sat|sun)(day)?s?\b")
TIME = re.compile(r"(?i)\b\d{1,2}(:\d{2})?\s*(a\.?m\.?|p\.?m\.?)|\b\d{1,2}:\d{2}\b|\bnoon\b|24/7|24 hours")
# times that are not when the place is open: services of worship, one-off events, online meetings
NOT_OPENING = re.compile(r"(?i)\bworship|\bmass\b|\bliturg|\bsermon|\bbible\b|\bprayer|\bcongregation|\bsunday (?:service|school)"
                         r"|\bzoom\b|\bonline\b|\bstream|\bvirtual|\bwebinar|\bthis (?:mon|tues|wednes|thurs|fri|satur|sun)day"
                         r"|\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.? \d{1,2}(?:st|nd|rd|th)?\b|\bjoin us\b"
                         r"|\bclick\b|\bspecial events?\b")


def opening_hours_only(text: str | None) -> str | None:
    """keep the parts of website hours text that are opening hours ('Monday-Thursday 9am-3pm'), dropping
    worship times, dated events and online meetings ('Join us every Sunday at 10:00am for worship!')"""
    parts = [x.strip(" ;,") for x in re.split(r";\s*", str(text or ""))]
    keep = [x for x in parts if x and DAY.search(x + " ") is not None or x and TIME.search(x)]
    keep = [x for x in keep if not NOT_OPENING.search(x)]
    return "; ".join(keep) or None


CONTACT_LINK = re.compile(r'href="([^"]+)"[^>]*>\s*([^<]{0,40}(?:contact|hours|location|visit|find us)[^<]{0,40})<', re.I)


def fetch(url: str, timeout: int = 15) -> str | None:
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            if "html" not in (r.headers.get("Content-Type") or "html"):
                return None
            return r.read(800_000).decode("utf-8", "replace")
    except Exception:
        return None


def allowed(url: str, cache: dict) -> bool:
    parts = urllib.parse.urlparse(url)
    base = f"{parts.scheme}://{parts.netloc}"
    if base not in cache:
        rp = urllib.robotparser.RobotFileParser()
        try:
            req = urllib.request.Request(base + "/robots.txt", headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=10) as r:
                rp.parse(r.read().decode("utf-8", "replace").splitlines())
        except Exception:
            rp.parse([])  # no robots.txt -> allowed
        cache[base] = rp
    return cache[base].can_fetch(UA, url)


DOW = {"monday": "Mo", "tuesday": "Tu", "wednesday": "We", "thursday": "Th", "friday": "Fr", "saturday": "Sa", "sunday": "Su"}


def hours_structured(page: str) -> str | None:
    """opening hours a site states as data (schema.org openingHours / openingHoursSpecification, or microdata),
    written the OpenStreetMap way: 'Mo-Fr 09:00-17:00; Sa 10:00-14:00'. More reliable than reading the text."""
    import json
    out = []
    for block in re.findall(r'(?is)<script[^>]+application/ld\+json[^>]*>(.*?)</script>', page)[:8]:
        try:
            data = json.loads(block.strip())
        except Exception:
            continue
        stack = data if isinstance(data, list) else [data]
        while stack:
            it = stack.pop()
            if isinstance(it, list):
                stack.extend(it)
                continue
            if not isinstance(it, dict):
                continue
            stack.extend(v for v in it.values() if isinstance(v, (dict, list)))
            oh = it.get("openingHours")
            for s in ([oh] if isinstance(oh, str) else oh if isinstance(oh, list) else []):
                if isinstance(s, str) and re.search(r"\d\d?:\d\d", s):
                    out.append(s.strip())
            spec = it.get("openingHoursSpecification")
            for sp in ([spec] if isinstance(spec, dict) else spec if isinstance(spec, list) else []):
                if not isinstance(sp, dict) or not sp.get("opens") or not sp.get("closes"):
                    continue
                days = sp.get("dayOfWeek")
                days = days if isinstance(days, list) else [days]
                ds = [DOW.get(str(d).rsplit("/", 1)[-1].lower()) for d in days]
                ds = [d for d in ds if d]
                o, c = str(sp["opens"])[:5], str(sp["closes"])[:5]
                if ds and re.fullmatch(r"\d\d:\d\d", o) and re.fullmatch(r"\d\d:\d\d", c) and o != c:
                    out.append(f"{','.join(ds)} {o}-{c}")
    for m in re.findall(r'itemprop=["\']openingHours["\'][^>]*content=["\']([^"\']+)', page, re.I):
        out.append(m.strip())
    out = list(dict.fromkeys(x for x in out if x))
    return "; ".join(out)[:400] if out else None


def hours_from(page: str) -> str | None:
    s = hours_structured(page)
    if s:
        return s  # structured data names the opening hours themselves
    t = re.sub(r"(?is)<(script|style|svg|noscript).*?</\1>", " ", page)
    lines = [re.sub(r"\s+", " ", x).strip() for x in html.unescape(re.sub(r"<[^>]+>", "\n", t)).split("\n")]
    out = []
    for i, x in enumerate(lines):
        if 4 < len(x) < 140 and DAY.search(x) and (TIME.search(x) or (i + 1 < len(lines) and TIME.search(lines[i + 1] or ""))):
            out.append(x if TIME.search(x) else f"{x} {lines[i + 1]}")
    out = list(dict.fromkeys(out))
    return opening_hours_only("; ".join(out[:8])[:600]) if out else None


def work(url: str, robots: dict) -> tuple:
    time.sleep(0.5)
    if not allowed(url, robots):
        return url, None, None, "robots disallow"
    page = fetch(url)
    if page is None:
        return url, None, None, "fetch failed"
    h = hours_from(page)
    if h:
        return url, h, url, "found"
    for href, _ in CONTACT_LINK.findall(page)[:2]:
        sub = urllib.parse.urljoin(url, html.unescape(href))
        if urllib.parse.urlparse(sub).netloc != urllib.parse.urlparse(url).netloc or not allowed(sub, robots):
            continue
        time.sleep(1)
        p2 = fetch(sub)
        h = hours_from(p2) if p2 else None
        if h:
            return url, h, sub, "found (contact page)"
    return url, None, None, "no hours on page"


def main():
    con = sqlite3.connect(DB, timeout=60)
    urls = [u for (u,) in con.execute(
        "select distinct website from services where is_toronto=1 and coalesce(is_duplicate,0)=0 "
        "and (hours is null or hours='') and website like 'http%'")]
    done = {u for (u,) in con.execute("select website from web_hours")} if con.execute(
        "select 1 from sqlite_master where name='web_hours'").fetchone() else set()
    if "--retry" in sys.argv:  # read again the sites where nothing was found, now that structured hours are read too
        redo = {u for (u,) in con.execute("select website from web_hours where status in ('no hours on page', 'fetch failed')")}
        done -= redo
    urls = [u for u in urls if u not in done]
    import random
    random.Random(7).shuffle(urls)  # spread requests across hosts
    print(f"{len(urls)} websites to check")
    robots, rows = {}, []
    con.execute("CREATE TABLE IF NOT EXISTS web_hours(website TEXT PRIMARY KEY, hours TEXT, found_on TEXT, status TEXT, fetched_at TEXT)")

    def safe(u):
        try:
            return work(u, robots)
        except Exception as e:  # one odd page must not stop the run
            return u, None, None, f"error: {type(e).__name__}"

    with ThreadPoolExecutor(max_workers=6) as ex:
        for i, r in enumerate(ex.map(safe, urls), 1):
            rows.append((*r, dt.datetime.now().isoformat(timespec="seconds")))
            # keep hours found before: a site that is down today keeps them
            con.execute("INSERT INTO web_hours VALUES(?,?,?,?,?) ON CONFLICT(website) DO UPDATE SET "
                        "hours=coalesce(excluded.hours, hours), found_on=coalesce(excluded.found_on, found_on), "
                        "status=case when excluded.hours is null and hours is not null then status else excluded.status end, "
                        "fetched_at=excluded.fetched_at", rows[-1])
            con.commit()
            if i % 50 == 0:
                print(f"  {i}/{len(urls)} checked, {sum(1 for x in rows if x[1])} with hours", flush=True)
    print(f"done: {sum(1 for x in rows if x[1])} of {len(rows)} sites had extractable hours")


if __name__ == "__main__":
    main()
