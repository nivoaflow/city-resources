"""Find agencies' intake, referral, registration and application forms on their own websites.

For each Toronto agency website, read the home page and up to four linked pages about access, intake, referral,
services or programs (robots.txt respected, about one page a second per worker), and keep links that are forms:
  - documents (PDF, Word) whose link text or file name says referral / intake / registration / application / consent
  - online forms (Google Forms, Microsoft Forms, JotForm, Formstack, Cognito, Typeform...) with such words nearby
The form itself is not downloaded or copied: the directory links to it, so the agency's current version is used.
Results go to `web_forms`; normalize.py attaches them to the listings for that website.

Run after normalize.py:  python -I enrich_forms.py && python -I normalize.py      (--recheck: read all sites again)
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
import enrich_about as EA  # noqa: E402

DB = ROOT / "data" / "city_resources.db"
LINK = re.compile(r'<a\b[^>]*href=["\']([^"\'#]+)["\'][^>]*>(.*?)</a>', re.I | re.S)
FORM_WORD = re.compile(r"(?i)\b(?:self[- ]?)?referr?als?\b|\brefer (?:a|yourself|someone)|\bintake\b|registration|\bregister\b|application|\bapply\b|"
                       r"consent|enrol+ment|sign[- ]?up|eligibility|request (?:for )?service|client form|new client|"
                       r"waitlist|wait list")
NOT_FORM = re.compile(r"(?i)job|career|employment opportunit|volunteer|donat|sponsor|vendor|tender|rfp|board|annual report|"
                      r"newsletter|privacy|policy|financial statement|audit|bylaw|minutes|agenda|media|press|staff|"
                      r"membership renewal|gala|event ticket|scholarship donor|accessibility plan|aoda|complaint")
DOC = re.compile(r"(?i)\.(pdf|docx?|rtf)(?:$|\?)")
ONLINE = re.compile(r"(?i)docs\.google\.com/forms|forms\.gle/|forms\.office\.com|forms\.microsoft\.com|jotform\.com|"
                    r"formstack\.com|cognitoforms\.com|typeform\.com|surveymonkey\.com/r/|wufoo\.com|airtable\.com/shr|"
                    r"formsite\.com|123formbuilder\.com|smartsheet\.com/b/form")


def label_of(text, url, kind):
    t = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", text or ""))).strip(" -–:|")
    if len(t) < 4 or re.fullmatch(r"(?i)(click here|here|download|pdf|link|form|view|open)", t):
        t = re.sub(r"[-_]+", " ", urllib.parse.unquote(Path(urllib.parse.urlparse(url).path).stem)).strip()
    t = t[:80]
    return f"{t} ({kind})" if kind and kind.lower() not in t.lower() else t


def forms_on(page, base):
    out = []
    for href, text in LINK.findall(page):
        url = urllib.parse.urljoin(base, html.unescape(href.strip()))
        if not url.startswith("http"):
            continue
        words = f"{re.sub(r'<[^>]+>', ' ', text)} {urllib.parse.unquote(url)}"
        if NOT_FORM.search(words) or not FORM_WORD.search(words):
            continue
        m = DOC.search(url)
        if m:
            out.append((url, label_of(text, url, m.group(1).upper().replace("DOCX", "Word").replace("DOC", "Word")), "document"))
        elif ONLINE.search(url):
            out.append((url, label_of(text, url, "online form"), "online form"))
        elif re.search(r"(?i)/(?:make-a-|self-|online-|client-|new-client-)?(referrals?|intake|registration|register|apply|"
                       r"application)(?:[-_](?:form|process|now|here|online))?/?$", urllib.parse.urlparse(url).path) \
                and urllib.parse.urlparse(url).netloc == urllib.parse.urlparse(base).netloc:
            out.append((url, label_of(text, url, ""), "form page"))
    # online forms placed inside the page itself
    for src in re.findall(r'<iframe\b[^>]*src=["\']([^"\']+)["\']', page, re.I):
        url = urllib.parse.urljoin(base, html.unescape(src))
        if ONLINE.search(url) and FORM_WORD.search(re.sub(r"<[^>]+>", " ", page)[:20000]):
            title = re.search(r"<h1[^>]*>(.*?)</h1>", page, re.I | re.S)
            out.append((base, label_of(title.group(1) if title else "Online form", base, "online form"), "online form"))
    seen, keep = set(), []
    for u, lab, kind in out:
        if u not in seen:
            seen.add(u)
            keep.append((u, lab, kind))
    return keep


def work(site, robots):
    try:
        return _work(site, robots)
    except Exception as e:  # one odd page (a malformed link) must not stop the run
        return site, [], f"error: {type(e).__name__}"


def _work(site, robots):
    time.sleep(0.5)
    if EA.SKIP.search(site):
        return site, [], "skipped (directory or social site)"
    if not EA.allowed(site, robots):
        return site, [], "robots disallow"
    page = EA.fetch(site)
    if page is None:
        return site, [], "fetch failed"
    found = [(u, lab, kind, site) for u, lab, kind in forms_on(page, site)]
    host = urllib.parse.urlparse(site).netloc
    links = [h for h, _ in EA.ACCESS_LINK.findall(page)] + [h for h, _ in EA.MORE_LINK.findall(page)]
    tried = set()
    for href in links:
        sub = urllib.parse.urljoin(site, html.unescape(href)).split("#")[0]
        if sub in tried or sub.rstrip("/") == site.rstrip("/") or urllib.parse.urlparse(sub).netloc != host \
                or DOC.search(sub) or not EA.allowed(sub, robots):
            continue
        tried.add(sub)
        time.sleep(1)
        p2 = EA.fetch(sub)
        if p2:
            found += [(u, lab, kind, sub) for u, lab, kind in forms_on(p2, sub)]
        if len(tried) >= 4:
            break
    uniq = {}
    for u, lab, kind, on in found:
        uniq.setdefault(u, (u, lab, kind, on))
    return site, list(uniq.values())[:6], "found" if uniq else "no forms"


def main():
    con = sqlite3.connect(DB, timeout=60)
    con.execute("CREATE TABLE IF NOT EXISTS web_forms(website TEXT, url TEXT, label TEXT, kind TEXT, found_on TEXT, "
                "fetched_at TEXT, PRIMARY KEY(website, url))")
    con.execute("CREATE TABLE IF NOT EXISTS web_forms_checked(website TEXT PRIMARY KEY, status TEXT, checked_at TEXT)")
    sites = [u for (u,) in con.execute("select distinct website from services where is_toronto=1 and "
                                       "coalesce(is_duplicate,0)=0 and website like 'http%'")]
    if "--recheck" not in sys.argv:
        done = {u for (u,) in con.execute("select website from web_forms_checked")}
        sites = [u for u in sites if u not in done]
    random.Random(9).shuffle(sites)
    print(f"{len(sites)} websites to check for forms", flush=True)
    robots, n_forms, n_sites = {}, 0, 0
    now = lambda: dt.datetime.now().isoformat(timespec="seconds")
    with ThreadPoolExecutor(max_workers=6) as ex:
        for i, (site, forms, status) in enumerate(ex.map(lambda s: work(s, robots), sites), 1):
            con.execute("INSERT OR REPLACE INTO web_forms_checked VALUES(?,?,?)", (site, status, now()))
            con.executemany("INSERT OR REPLACE INTO web_forms VALUES(?,?,?,?,?,?)",
                            [(site, u, lab, kind, on, now()) for u, lab, kind, on in forms])
            con.commit()  # keep the database free for other writers between sites
            n_forms += len(forms)
            n_sites += bool(forms)
            if i % 100 == 0:
                con.commit()
                print(f"  {i}/{len(sites)} checked: {n_sites} sites with forms, {n_forms} forms", flush=True)
    con.commit()
    print(f"done: {n_sites} sites with forms, {n_forms} forms")


if __name__ == "__main__":
    main()
