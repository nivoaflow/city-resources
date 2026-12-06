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
import time
import urllib.parse
import urllib.request
import urllib.robotparser
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DB = ROOT / "data" / "city_resources.db"
UA = "city-resources-research/0.1 (open data collection)"
DAY = re.compile(r"(?i)\b(mon|tues?|wed|thur?s?|fri|sat|sun)(day)?s?\b")
TIME = re.compile(r"(?i)\b\d{1,2}(:\d{2})?\s*(a\.?m\.?|p\.?m\.?)|\b\d{1,2}:\d{2}\b|\bnoon\b|24/7|24 hours")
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


def hours_from(page: str) -> str | None:
    t = re.sub(r"(?is)<(script|style|svg|noscript).*?</\1>", " ", page)
    lines = [re.sub(r"\s+", " ", x).strip() for x in html.unescape(re.sub(r"<[^>]+>", "\n", t)).split("\n")]
    out = []
    for i, x in enumerate(lines):
        if 4 < len(x) < 140 and DAY.search(x) and (TIME.search(x) or (i + 1 < len(lines) and TIME.search(lines[i + 1] or ""))):
            out.append(x if TIME.search(x) else f"{x} {lines[i + 1]}")
    out = list(dict.fromkeys(out))
    return "; ".join(out[:8])[:600] if out else None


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
    con = sqlite3.connect(DB)
    urls = [u for (u,) in con.execute(
        "select distinct website from services where is_toronto=1 and coalesce(is_duplicate,0)=0 "
        "and (hours is null or hours='') and website like 'http%'")]
    done = {u for (u,) in con.execute("select website from web_hours")} if con.execute(
        "select 1 from sqlite_master where name='web_hours'").fetchone() else set()
    urls = [u for u in urls if u not in done]
    import random
    random.Random(7).shuffle(urls)  # spread requests across hosts
    print(f"{len(urls)} websites to check")
    robots, rows = {}, []
    with ThreadPoolExecutor(max_workers=6) as ex:
        for i, r in enumerate(ex.map(lambda u: work(u, robots), urls), 1):
            rows.append((*r, dt.datetime.now().isoformat(timespec="seconds")))
            if i % 50 == 0:
                print(f"  {i}/{len(urls)} checked, {sum(1 for x in rows if x[1])} with hours", flush=True)
    con.execute("CREATE TABLE IF NOT EXISTS web_hours(website TEXT PRIMARY KEY, hours TEXT, found_on TEXT, status TEXT, fetched_at TEXT)")
    con.executemany("INSERT OR REPLACE INTO web_hours VALUES(?,?,?,?,?)", rows)
    con.commit()
    print(f"done: {sum(1 for x in rows if x[1])} of {len(rows)} sites had extractable hours")


if __name__ == "__main__":
    main()
