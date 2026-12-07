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
import enrich_hours  # noqa: E402
from enrich_hours import allowed  # noqa: E402

DB = ROOT / "data" / "city_resources.db"
# names this reader honestly, in the form most sites accept (some refuse bare tool names)
enrich_hours.UA = "Mozilla/5.0 (compatible; city-resources-research/0.2; reads public agency pages, respects robots.txt)"


def fetch(url, timeout=25):
    for attempt in range(2):
        page = enrich_hours.fetch(url, timeout)
        if page is not None:
            return page
        time.sleep(2)
    return None


# a domain that lapsed and now sells something else, or a page about another country
SPAM = re.compile(r"(?i)casino|betting|\bslots?\b|sportsbook|poker|crypto|bitcoin|viagra|cialis|\bcbd\b|payday|porn|escort|"
                  r"\bessay writ|replica|\bbet\b|CAD players|online players|real money|bonus code")
ABROAD = re.compile(r"(?i)\b(?:Ohio|Texas|California|Florida|New York|Illinois|Michigan|Pennsylvania|Georgia|Arizona|"
                    r"Washington, DC|United States|U\.S\.|USA|United Kingdom|\bUK\b|Australia|India|Nigeria)\b")
HOME = re.compile(r"(?i)Toronto|Ontario|Canada|Canadian|Scarborough|Etobicoke|North York|GTA")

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
    (r"walk-ins?\b|walk in (?:basis|clinic|hours|service|counsel)|drop-in\b|drop in (?:hours|program|centre|center)|"
     r"no appointment|without an appointment", 3),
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
# second choice when no intake page is linked: the pages that usually say it
MORE_LINK = re.compile(r'href="([^"#]+)"[^>]*>\s*([^<]{0,30}(?:services|programs|contact|about|get support|referrals?|'
                       r'how we can help|what we do|visit|locations?|faq)[^<]{0,30})<', re.I)


def jsonld_description(page):
    """the description in the page's schema.org data (Organization, LocalBusiness, NGO...), if any"""
    import json
    for block in re.findall(r'(?is)<script[^>]+application/ld\+json[^>]*>(.*?)</script>', page)[:6]:
        try:
            data = json.loads(block.strip())
        except Exception:
            continue
        items = data if isinstance(data, list) else data.get("@graph", [data]) if isinstance(data, dict) else []
        for it in items:
            if isinstance(it, dict) and re.search(r"Organization|LocalBusiness|NGO|GovernmentOffice|MedicalClinic|"
                                                  r"CivicStructure|Library|ChildCare|Place", str(it.get("@type"))):
                d = good_desc(str(it.get("description") or ""))
                if d:
                    return d
    return None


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
    s = re.sub(r"\s+", " ", html.unescape(html.unescape(s or ""))).strip()
    if not (40 <= len(s) <= 1200) or BAD.search(s) or SPAM.search(s) or len(s.split()) < 8:
        return None
    if ABROAD.search(s) and not HOME.search(s):
        return None  # about a place in another country
    if s.count("|") >= 2 or sum(c.isupper() for c in s) > 0.4 * sum(c.isalpha() for c in s):
        return None  # a title or a menu, not a sentence
    s = clip(s, 320)
    return s if re.search(r"[.!?…)\"”]$", s) else s.rstrip(",;: ") + "…"  # a summary the site cut short


def description_from(page):
    d = jsonld_description(page)
    if d:
        return d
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
            if 25 <= len(s) <= 260 and not NOT_ACCESS.search(s) and not BAD.search(s) and not SPAM.search(s) \
                    and not (ABROAD.search(s) and not HOME.search(s)):
                score = sum(w for rx, w in ACCESS_RX if rx.search(s))
                if score >= 3:
                    sents.append((score, s))
    if not sents:
        return None
    seen, pick = set(), []
    for score, s in sorted(sents, key=lambda x: -x[0]):
        k = re.sub(r"\W+", " ", s.lower()).strip()[:60]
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
    if len(SPAM.findall(re.sub(r"<[^>]+>", " ", page))) >= 3:
        return url, None, None, None, None, "looks hijacked (unrelated content)"
    desc, acc, acc_on = description_from(page), access_from(page), url
    if not acc:  # intake pages first, then the pages that usually say how to start
        host = urllib.parse.urlparse(url).netloc
        links = [h for h, _ in ACCESS_LINK.findall(page)] + [h for h, _ in MORE_LINK.findall(page)]
        tried = set()
        for href in links:
            sub = urllib.parse.urljoin(url, html.unescape(href)).split("#")[0]
            if sub in tried or sub.rstrip("/") == url.rstrip("/") or urllib.parse.urlparse(sub).netloc != host \
                    or re.search(r"(?i)\.(pdf|jpe?g|png|docx?)$|mailto:|tel:", sub) or not allowed(sub, robots):
                continue
            tried.add(sub)
            time.sleep(1)
            p2 = fetch(sub)
            acc = access_from(p2) if p2 else None
            if p2 and not desc:
                desc = description_from(p2)
            if acc:
                acc_on = sub
                break
            if len(tried) >= 4:
                break
    return url, desc, url if desc else None, acc, acc_on if acc else None, "found" if desc or acc else "nothing usable"


def save(con, rows):
    """keep what an earlier read found when this read finds nothing (a site that is down today)"""
    con.executemany(
        "INSERT INTO web_about VALUES(?,?,?,?,?,?,?) ON CONFLICT(website) DO UPDATE SET "
        "description=coalesce(excluded.description, description), description_on=coalesce(excluded.description_on, description_on), "
        "access=coalesce(excluded.access, access), access_on=coalesce(excluded.access_on, access_on), "
        "status=case when excluded.status='fetch failed' and status!='fetch failed' then status else excluded.status end, "
        "fetched_at=excluded.fetched_at", rows)
    con.commit()


def main():
    con = sqlite3.connect(DB)
    con.execute("CREATE TABLE IF NOT EXISTS web_about(website TEXT PRIMARY KEY, description TEXT, description_on TEXT, "
                "access TEXT, access_on TEXT, status TEXT, fetched_at TEXT)")
    urls = [u for (u,) in con.execute(
        "select distinct website from services where is_toronto=1 and coalesce(is_duplicate,0)=0 and website like 'http%' "
        "and (coalesce(description,'')='' or coalesce(application,'')='')")]
    if "--retry" in sys.argv:  # sites that failed, or gave no intake details, read again with the deeper search
        redo = {u for (u,) in con.execute("select website from web_about where status not like 'skipped%' "
                                          "and status != 'robots disallow' and access is null")}
        urls = [u for u in urls if u in redo]
    elif "--recheck" not in sys.argv:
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
                save(con, rows)
                rows = []
    save(con, rows)
    # earlier results pass today's checks too (hijacked domains, other countries, false "walk in" matches)
    fixed = []
    for w, d, a in con.execute("select website, description, access from web_about where description is not null or access is not null").fetchall():
        d2 = good_desc(d) if d else None
        a2 = access_from(html.escape(a)) if a else None
        if (d2 or None) != (d or None) or (a2 or None) != (a or None):
            fixed.append((d2, a2, w))
    con.executemany("update web_about set description=?, access=? where website=?", fixed)
    con.execute("update web_about set description_on=null where description is null")
    con.execute("update web_about set access_on=null where access is null")
    con.commit()
    print(f"re-checked earlier results: {len(fixed)} changed")
    n = con.execute("select count(*), sum(description is not null), sum(access is not null) from web_about").fetchone()
    print(f"done: {n[0]} sites read, {n[1]} with a description, {n[2]} with how to get in")


if __name__ == "__main__":
    main()
