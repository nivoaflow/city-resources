"""Check listings against the organizations' own websites, and fill in what is missing.

Two steps, so a reader decides what a page says rather than a pattern:

1. collect: for Toronto listings with a website and something missing (hours, how to get help, who it's for, what
   they do), fetch the listing's page and up to three linked pages on the same site that look like hours, contact,
   location or "get help" pages, respecting robots.txt. Keep only the lines that matter (days and times, intake,
   eligibility, cost, languages, closures), at most a few thousand characters a site, in data/site_checks/queue.jsonl.

       python -I check_sites.py collect --limit 300
       python -I check_sites.py collect --limit 400 --stale-days 180   (also fetch again sites read over 180 days ago)

2. read: a reader goes through the queue in batches and writes what each site says, and only that, to
   data/site_checks/answers.jsonl, one line a website:
       {"website": ..., "status": "ok" | "closed" | "moved" | "no info", "hours": "Monday to Friday 9 am to 5 pm",
        "application": ..., "eligibility": ..., "cost": ..., "languages": ..., "description": ...,
        "url": the page that says it, "checked": "2026-12-07", "note": ...}

       python -I check_sites.py batch 3            print batch 3 of the queue (25 sites) to read
       python -I check_sites.py todo               how many queued sites have no answer yet

normalize.py fills empty fields from answers.jsonl, marked "agency website (read <date>)", and the site asks people
to call to confirm. A site that says a place closed or moved marks the listing unconfirmed with that note.
Only websites behind at most three Toronto listings are queued: one homepage cannot speak for many locations.
"""
from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import re
import sqlite3
import sys
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from enrich_hours import allowed, fetch  # noqa: E402  (robots.txt-aware, polite user agent)

DB = ROOT / "data" / "city_resources.db"
DIR = ROOT / "data" / "site_checks"
QUEUE, ANSWERS = DIR / "queue.jsonl", DIR / "answers.jsonl"

# the kinds of help where an open door matters most come first
ORDER = ["food", "housing_shelter", "mental_health_addictions", "health", "settlement_newcomer", "legal",
         "income_financial", "employment", "disability", "indigenous", "community_hub", "child_family",
         "education_training", "government_services"]
# other directories, not the organization's own site: checking means the organization's own words (and no 211)
DIRECTORY = re.compile(r"(?i)//([\w-]+\.)*(navigi\.ca|211\w*\.ca|211\.org|findhelp\.\w+|settlement\.org|thehealthline\.ca|"
                       r"[\w-]*healthline[\w-]*\.ca|lignesante[\w-]*\.ca|helpseeker\.\w+|inform\w*\.ca)(/|$)")
# pages about the organization itself, not about getting help
SIDE_PAGE = re.compile(r"(?i)/(careers?|jobs|employment-opportunities|membership|accessib\w*|aoda|donat\w*|ways-to-give|"
                       r"privacy|board|leadership|staff|annual-reports?|financials?|news|blog|media|press|"
                       r"livestream|history|our-story|sponsor\w*|advertis\w*)(/|$|-)")
LINK_WORDS = re.compile(r"(?i)hours|contact|location|visit|find us|get help|access|intake|eligib|referral|how to|"
                        r"drop.?in|food bank|meal|clinic|services|programs?\b|about")
KEEP = re.compile(r"(?i)\b(mon|tue|wed|thu|fri|sat|sun)\w*\b|\d{1,2}(:\d\d)?\s*(a\.?m|p\.?m)|\bnoon\b|24/7|hours|"
                  r"\bopen|closed|closing|drop.?in|walk.?in|appointment|intake|referr|register|sign up|apply|"
                  r"eligib|who can|qualif|must be|ages?\b|years old|youth|senior|women|newcomer|refugee|"
                  r"free\b|no cost|fee|\$\d|cost|language|speak|interpret|call us|phone|email|"
                  r"moved to|new location|relocat|permanently|no longer|ceased|wound down|"
                  r"\b[A-Z]\d[A-Z] ?\d[A-Z]\d\b|\b\d{1,5} [A-Z][\w.' -]{2,30} (st|ave|rd|blvd|dr|cres|way|ct|pl|sq|lane|street|avenue|road|drive)\b")
NOISE = re.compile(r"(?i)cookie|privacy policy|javascript|all rights reserved|subscribe|newsletter|donate now|"
                   r"skip to|toggle navigation|follow us|copyright|©")


def page_text(page: str) -> tuple[str, list[str]]:
    """(title and description, the page's visible lines)"""
    meta = []
    for rx in (r"<title[^>]*>(.*?)</title>", r'<meta[^>]+name="description"[^>]+content="([^"]*)"',
               r'<meta[^>]+property="og:description"[^>]+content="([^"]*)"'):
        m = re.search(rx, page, re.S | re.I)
        if m and m.group(1).strip():
            meta.append(html.unescape(re.sub(r"\s+", " ", m.group(1))).strip())
    t = re.sub(r"(?is)<(script|style|svg|noscript|head|iframe)\b.*?</\1>", " ", page)
    t = re.sub(r"(?i)<br\s*/?>|</(p|div|li|h\d|tr|td|th|dt|dd|section|article|span)>", "\n", t)
    lines = [html.unescape(re.sub(r"\s+", " ", x)).strip() for x in re.sub(r"<[^>]+>", " ", t).split("\n")]
    return " | ".join(dict.fromkeys(meta)), [x for x in lines if 2 < len(x) < 400]


def relevant(lines: list[str], cap: int) -> str:
    """the lines that matter, with the line before each for context (headings like 'Food Bank Hours')"""
    keep = set()
    for i, x in enumerate(lines):
        if KEEP.search(x) and not NOISE.search(x):
            keep.update({i - 1, i} if i and len(lines[i - 1]) < 80 else {i})
    out, n = [], 0
    for i in sorted(keep):
        x = lines[i][:260]
        if x in out:
            continue
        out.append(x)
        n += len(x) + 1
        if n > cap:
            break
    return "\n".join(out)


STOP = {"program", "programs", "services", "service", "community", "centre", "center", "toronto", "site", "the", "and",
        "for", "with", "inc", "society", "association", "organization", "project", "group", "church", "united"}


def name_words(site: dict) -> list[str]:
    """words from the listing names that a link to the program's page would use ('soup', 'food access')"""
    ws = set()
    for l in site["listings"]:
        for w in re.findall(r"[a-z]{4,}", (l["name"] or "").lower().split(" - ")[-1]):
            if w not in STOP:
                ws.add(w)
    return sorted(ws)


def links(page: str, base: str, words: list[str] = ()) -> list[str]:
    host = urllib.parse.urlparse(base).netloc.removeprefix("www.")
    found = []
    for href, text in re.findall(r'<a[^>]+href="([^"#]+)"[^>]*>(.*?)</a>', page, re.S | re.I):
        text = re.sub(r"<[^>]+>|\s+", " ", text).strip()
        u = urllib.parse.urljoin(base, html.unescape(href))
        if urllib.parse.urlparse(u).netloc.removeprefix("www.") != host or SIDE_PAGE.search(u) or \
                re.search(r"(?i)\.(pdf|jpe?g|png|docx?)$|/wp-content/|mailto:|tel:", u):
            continue
        hay = (text + " " + u).lower()
        score = 3 if words and sum(w in hay for w in words) >= min(2, len(words)) else \
            2 if re.search(r"(?i)hours|contact|location|get help|access|intake|eligib", hay) else \
            1 if LINK_WORDS.search(hay) else 0
        if score and u.rstrip("/") != base.rstrip("/"):
            found.append((-score, u))
    return [u for _, u in sorted(dict.fromkeys(found))][:3]


def collect_one(site: dict, robots: dict) -> dict:
    url = site["website"]
    out = dict(site, pages=[], checked_at=dt.date.today().isoformat())
    if not allowed(url, robots):
        out["problem"] = "robots.txt asks automated readers not to"
        return out
    page = fetch(url, 20)
    if page is None:
        time.sleep(3)
        page = fetch(url, 45)  # slow sites get one more, longer try
    if page is None:  # the program's page moved: start again from the organization's homepage
        parts = urllib.parse.urlparse(url)
        home = f"{parts.scheme}://{parts.netloc}/"
        page = fetch(home, 30) if home.rstrip("/") != url.rstrip("/") and allowed(home, robots) else None
        if page is None:
            out["problem"] = "the page did not load"
            return out
        out["problem"] = f"the listing's page is gone; read from the homepage {home}"
        url = home
    meta, lines = page_text(page)
    out["about"] = meta[:400]
    out["pages"].append({"url": url, "text": relevant(lines, 2200)})
    if len("".join(lines)) < 300:
        out["problem"] = "the page has almost no text (built by scripts)"
    for sub in links(page, url, name_words(site)):
        if not allowed(sub, robots):
            continue
        time.sleep(1)
        p2 = fetch(sub, 20)
        if p2:
            out["pages"].append({"url": sub, "text": relevant(page_text(p2)[1], 1400)})
    return out


def safe_collect(site: dict, robots: dict) -> dict:
    """one broken address ('[latest-announcement-URL]') must not stop the run"""
    try:
        return collect_one(site, robots)
    except Exception as e:
        return dict(site, pages=[], checked_at=dt.date.today().isoformat(), problem=f"the address could not be read ({type(e).__name__})")


def queue_sites(limit: int, skip: set, again: set = frozenset()) -> list[dict]:
    """websites to read: those with something missing on a listing, and those in `again` (read too long ago)"""
    con = sqlite3.connect(DB, timeout=60)
    rows = con.execute("""
        select website, need, name, address, hours, application, eligibility, description, phone, service_id,
               hours_source, coalesce(hours_updated, last_updated)
        from services where is_toronto=1 and coalesce(is_duplicate,0)=0 and website like 'http%'
          and coalesce(website_status,'') not in ('unreachable') and website_status not like 'website broken%'""").fetchall()
    by = {}
    for w, need, name, addr, hrs, app, elig, desc, phone, sid, hsrc, hdate in rows:
        # hours from a list two or more years old count as missing: the site may say what they are now
        year = re.search(r"(?:19|20)\d\d", str(hdate or ""))
        old = bool(hrs) and (hsrc or "source") == "source" and year and int(year.group()) <= dt.date.today().year - 2
        by.setdefault(w, []).append(dict(need=need, name=name, address=addr, has_hours=bool(hrs) and not old, has_how=bool(app),
                                         has_who=bool(elig), has_what=bool(desc), phone=phone, service_id=sid))
    sites = []
    for w, ls in by.items():
        if len(ls) > 3 or w in skip or DIRECTORY.search(w):
            continue
        missing = sorted({k for l in ls for k, f in [("hours", "has_hours"), ("how to get help", "has_how"),
                                                     ("who it's for", "has_who"), ("what they do", "has_what")] if not l[f]})
        if not missing and w not in again:
            continue
        rank = min(ORDER.index(l["need"]) if l["need"] in ORDER else 99 for l in ls)
        sites.append((rank, -len(missing), w, dict(website=w, missing=missing, listings=[
            {k: l[k] for k in ("service_id", "name", "address", "phone", "need")} for l in ls])))
    return [s for *_, s in sorted(sites, key=lambda x: x[:3])][:limit]


def load(p: Path) -> list[dict]:
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()] if p.exists() else []


def main(argv=None):
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["collect", "batch", "todo"])
    ap.add_argument("n", nargs="?", type=int, default=0)
    ap.add_argument("--limit", type=int, default=300)
    ap.add_argument("--size", type=int, default=25)
    ap.add_argument("--all", action="store_true", help="batch: include sites already answered (for a second reading)")
    ap.add_argument("--stale-days", type=int, default=0,
                    help="collect: also re-fetch websites whose newest reading is older than this many days")
    a = ap.parse_args(argv)
    DIR.mkdir(parents=True, exist_ok=True)
    read_on = {}  # each website's newest reading
    for x in load(ANSWERS):
        w = x["website"].strip()
        read_on[w] = max(read_on.get(w, ""), str(x.get("checked") or ""))
    if a.cmd == "collect":
        queued = load(QUEUE)
        have = {x["website"].strip() for x in queued}
        cutoff = (dt.date.today() - dt.timedelta(days=a.stale_days)).isoformat() if a.stale_days else ""
        again = {w for w, d in read_on.items() if cutoff and d < cutoff}
        todo = queue_sites(a.limit, have - again, again)
        print(f"collecting {len(todo)} websites ({sum(1 for t in todo if t['website'].strip() in again)} of them "
              f"read over {a.stale_days} days ago)", flush=True)
        robots, fresh = {}, {}
        with ThreadPoolExecutor(max_workers=4) as ex:
            for i, res in enumerate(ex.map(lambda s: safe_collect(s, robots), todo), 1):
                fresh[res["website"].strip()] = res
                if i % 25 == 0:
                    print(f"  {i}/{len(todo)}", flush=True)
        # a site fetched again replaces its old page text in the queue
        kept = [x for x in queued if x["website"].strip() not in fresh]
        QUEUE.write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in kept + list(fresh.values())),
                         encoding="utf-8")
        return
    q = load(QUEUE)
    # to read: no reading yet, or the newest reading is older than the page text fetched for it
    unread = lambda x: read_on.get(x["website"].strip(), "") < str(x.get("checked_at") or "")
    if a.cmd == "todo":
        print(f"{len(q)} queued, {len(read_on)} answered, {sum(1 for x in q if unread(x))} to read")
        return
    open_ = q if a.all else [x for x in q if unread(x)]
    for s in open_[a.n * a.size:(a.n + 1) * a.size]:
        print(f"### {s['website']}\nmissing: {', '.join(s['missing'])}")
        for l in s["listings"]:
            print(f"listing: {l['name']} | {l['address'] or 'no address'} | {l['need']}")
        if s.get("problem"):
            print(f"problem: {s['problem']}")
        if s.get("about"):
            print(f"about: {s['about']}")
        seen = set()  # menus and footers repeat on every page of a site: show each line once
        for p in s["pages"]:
            if SIDE_PAGE.search(p["url"]):
                continue
            fresh = [x for x in p["text"].split("\n") if x and x not in seen]
            seen.update(fresh)
            if fresh:
                print(f"-- {p['url']}\n" + "\n".join(fresh))
        print()


if __name__ == "__main__":
    main()
