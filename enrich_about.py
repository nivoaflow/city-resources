"""Fill missing "what they do" and "how to get help" from agencies' own public websites.

For Toronto listings with a website but no description or no intake details, read the page (and up to two linked
pages about access, intake, referral or eligibility on the same site), respecting robots.txt, and keep:

  description  the page's own summary (meta description), or the first paragraph that says what the agency does
  access       up to two sentences about how to get in: walk-in, referral, appointment, intake line, eligibility

Results go to the `web_about` table; normalize.py merges them into listings that lack them and marks them as read
automatically from the agency's website, for a person to check. Short excerpts only, always shown with a link back.

Run after normalize.py:  python -I enrich_about.py && python -I normalize.py
    --recheck   read again sites read before (default: only new ones)
"""
from __future__ import annotations

import datetime as dt
import html
import random
import re
import sqlite3
import sys
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))  # -I leaves the script folder off the path
from enrich_hours import allowed, fetch  # noqa: E402

DB = ROOT / "data" / "city_resources.db"

# sites that list many unrelated places, or whose pages say nothing about one agency
SKIP = re.compile(r"(?i)//(?:[\w-]+\.)?(?:navigi\.ca|211central\.ca|211ontario\.ca|211toronto\.ca|findhelp\.ca|google\.|goo\.gl|"
                  r"facebook\.com|instagram\.com|linkedin\.com|twitter\.com|x\.com|youtube\.com|eventbrite\.|canada\.ca|"
                  r"ontario\.ca|bit\.ly|linktr\.ee)")
BAD = re.compile(r"(?i)cookie|javascript|your browser|page not found|could not be found|doesn.t exist|has been moved|no longer available|under construction|\b404\b|log ?in\b|sign ?in\b|sign up for|subscribe|"
                 r"newsletter|copyright|all rights reserved|lorem ipsum|privacy policy|terms of use|skip to|"
                 r"donate now|shop now|add to cart|buy now|\bcasino\b|\bloans?\b.*\bfast\b")
NOT_ACCESS = re.compile(r"(?i)career|job posting|we are hiring|join our team|position|volunteer|donat|resume|cover letter|"
                        r"board of directors|annual report|tender|rfp|newsletter|media inquir|privacy|cookie|staff login")
ACCESS = [  # (pattern, weight): what says how a person gets in
    (r"no referral|without a referral|self[- ]referr|refer yourself", 3),
    (r"referral (?:is |are )?(?:not )?(?:required|needed)|need(?:s)? a referral|referred by|referral from", 3),
    (r"walk[- ]?ins?\b|drop[- ]in|no appointment|without an appointment", 3),
    (r"by appointment|book an appointment|make an appointment|schedule an appointment|appointments? (?:are|is) (?:required|available)", 3),
    (r"\bintake\b", 2), (r"eligib", 2), (r"to register|register (?:online|by|at|in person)|registration is", 2),
    (r"to apply|apply (?:online|by|in person|through)|application form", 2),
    (r"call (?:us )?(?:at |on )?(?:\(?\d{3})?.{0,20}to (?:book|register|make|speak|get)|call our", 2),
    (r"first[- ]come|wait ?list|waiting list", 1), (r"free of charge|no cost|\bfree\b", 1), (r"\bfee\b|sliding scale", 1),
    (r"health card|\bohip\b|photo id|proof of (?:address|income|id)", 1), (r"\bages? \d|years old|aged \d", 1),
]
ACCESS_RX = [(re.compile(p, re.I), w) for p, w in ACCESS]
ACCESS_LINK = re.compile(r'href="([^"#]+)"[^>]*>\s*([^<]{0,50}(?:how to (?:access|apply|get|register)|get help|get started|'
                         r'intake|referral|eligib|access (?:our )?services?|new (?:clients?|patients?)|register|'
                         r'who we serve|our services|programs? (?:and|&) services)[^<]{0,40})<', re.I)


def text_of(page):
    t = re.sub(r"(?is)<(script|style|svg|noscript|nav|footer|header|form|select|button)\b.*?</\1>", " ", page)
    t = re.sub(r"(?i)<br\s*/?>|</(p|div|li|h\d|tr|section|article)>", "\n", t)
    return [re.sub(r"\s+", " ", html.unescape(x)).strip() for x in re.sub(r"<[^>]+>", " ", t).split("\n")]


def clip(s, n):
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) <= n:
        return s
    cut = s[:n]
    end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    return cut[:end + 1] if end > n * 0.5 else cut[:cut.rfind(" ")].rstrip(",;:") + "…"


def good_desc(s):
    s = re.sub(r"\s+", " ", html.unescape(s or "")).strip()
    if not (40 <= len(s) <= 1200) or BAD.search(s) or len(s.split()) < 8:
        return None
    if s.count("|") >= 2 or sum(c.isupper() for c in s) > 0.4 * sum(c.isalpha() for c in s):
        return None  # a title or a menu, not a sentence
    return clip(s, 320)


def description_from(page):
    for rx in (r'<meta[^>]+(?:name|property)=["\'](?:og:)?description["\'][^>]+content=["\']([^"\']+)',
               r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:name|property)=["\'](?:og:)?description'):
        m = re.search(rx, page, re.I)
        d = good_desc(m.group(1)) if m else None
        if d:
            return d
    for para in re.findall(r"(?is)<p\b[^>]*>(.*?)</p>", page)[:40]:
        p = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", para))).strip()
        if 60 <= len(p) <= 600 and re.search(r"(?i)\b(provides?|offers?|supports?|helps?|serves?|delivers?|runs?|is a (?:non-?profit|charit|communit|registered))\b", p):
            d = good_desc(p)
            if d:
                return d
    return None


def access_from(page):
    sents = []
    for line in text_of(page):
        for s in re.split(r"(?<=[.!?])\s+", line):
            if 25 <= len(s) <= 260 and not NOT_ACCESS.search(s) and not BAD.search(s):
                score = sum(w for rx, w in ACCESS_RX if rx.search(s))
                if score >= 3:
                    sents.append((score, s))
    if not sents:
        return None
    seen, pick = set(), []
    for score, s in sorted(sents, key=lambda x: -x[0]):
        k = s.lower()[:60]
        if k not in seen:
            seen.add(k)
            pick.append(s)
        if len(pick) == 2:
            break
    order = {s: i for i, (_, s) in enumerate(sents)}
    return clip(" ".join(sorted(pick, key=lambda s: order[s])), 360)


def work(url, robots):
    time.sleep(0.5)
    if SKIP.search(url):
        return url, None, None, None, None, "skipped (directory or social site)"
    if not allowed(url, robots):
        return url, None, None, None, None, "robots disallow"
    page = fetch(url)
    if page is None:
        return url, None, None, None, None, "fetch failed"
    desc, acc, acc_on = description_from(page), access_from(page), url
    if not acc:
        host = urllib.parse.urlparse(url).netloc
        for href, _ in ACCESS_LINK.findall(page)[:2]:
            sub = urllib.parse.urljoin(url, html.unescape(href))
            if urllib.parse.urlparse(sub).netloc != host or not allowed(sub, robots):
                continue
            time.sleep(1)
            p2 = fetch(sub)
            acc = access_from(p2) if p2 else None
            if acc:
                acc_on = sub
                break
    return url, desc, url if desc else None, acc, acc_on if acc else None, "found" if desc or acc else "nothing usable"


def main():
    con = sqlite3.connect(DB)
    con.execute("CREATE TABLE IF NOT EXISTS web_about(website TEXT PRIMARY KEY, description TEXT, description_on TEXT, "
                "access TEXT, access_on TEXT, status TEXT, fetched_at TEXT)")
    urls = [u for (u,) in con.execute(
        "select distinct website from services where is_toronto=1 and coalesce(is_duplicate,0)=0 and website like 'http%' "
        "and (coalesce(description,'')='' or coalesce(application,'')='')")]
    if "--recheck" not in sys.argv:
        done = {u for (u,) in con.execute("select website from web_about")}
        urls = [u for u in urls if u not in done]
    random.Random(7).shuffle(urls)  # spread requests across hosts
    print(f"{len(urls)} websites to read", flush=True)
    robots, rows = {}, []
    with ThreadPoolExecutor(max_workers=6) as ex:
        for i, r in enumerate(ex.map(lambda u: work(u, robots), urls), 1):
            rows.append((*r, dt.datetime.now().isoformat(timespec="seconds")))
            if i % 200 == 0:
                print(f"  {i}/{len(urls)} read: {sum(1 for x in rows if x[1])} descriptions, "
                      f"{sum(1 for x in rows if x[3])} access notes", flush=True)
                con.executemany("INSERT OR REPLACE INTO web_about VALUES(?,?,?,?,?,?,?)", rows)
                con.commit()
                rows = []
    con.executemany("INSERT OR REPLACE INTO web_about VALUES(?,?,?,?,?,?,?)", rows)
    con.commit()
    n = con.execute("select count(*), sum(description is not null), sum(access is not null) from web_about").fetchone()
    print(f"done: {n[0]} sites read, {n[1]} with a description, {n[2]} with how to get in")


if __name__ == "__main__":
    main()
