"""Find dead agency websites, archive the listings that depend on them, and keep them out on every rebuild.

How a site is judged (two passes per run, at least --gap minutes apart):
  dead        hard failure on both passes: domain gone (DNS), connection refused, HTTP 404/410,
              or a parked / for-sale domain page.
  unreachable soft failure (timeout, TLS error, 5xx). Never archived on one run; becomes
              'dead' after --soft-runs separate runs on different days.
  blocked     the site refuses automated checks (401/403/429) but works in a browser: the link is kept
              and shown, and it never becomes 'dead' (we do not try to get around a block).
  ok          page loads.

What happens to a dead site:
  - listings from website-dependent sources (directories, old lists) are archived;
  - listings from current official sources are kept but flagged 'website broken'.
The archive is a permanent suppression list (`suppressions` table). normalize.py removes suppressed
listings on every run, so they do not come back when sources are re-downloaded.
Restore one by hand:   python -I check_links.py --restore https://example.org

Run:  python -I check_links.py [--gap 10] [--toronto-only]   then   python -I normalize.py
"""
from __future__ import annotations

import argparse
import datetime as dt
import socket
import sqlite3
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DB = ROOT / "data" / "city_resources.db"
HEADERS = {"User-Agent": "city-resources-research/0.1 (link check)", "Accept": "*/*", "Connection": "close"}
PARKED_TEXT = ("domain is for sale", "this domain may be for sale", "buy this domain", "domain has expired",
               "this domain name is parked", "parked free", "hugedomains", "is available for purchase",
               "account suspended", "this site can't be reached")
PARKED_HOSTS = ("sedo", "afternic", "hugedomains", "dan.com", "godaddy.com/domainsearch", "parkingcrew", "bodis",
                "above.com", "undeveloped.com", "domainmarket")
# Sources whose listings are only as good as their website: archive these when the site is dead.
WEBSITE_DEPENDENT = {"navigi_on", "on_settlement_agencies", "on_es_providers_2019", "on_cymh", "dis_odsp_es",
                     "ind_tor_orgs", "food_feedontario", "legal_cleo_toronto", "on_physio", "tor_211_legacy"}


def setup(con):
    con.executescript("""
    CREATE TABLE IF NOT EXISTS link_checks(website TEXT, checked_at TEXT, pass INTEGER, outcome TEXT, kind TEXT, detail TEXT);
    CREATE TABLE IF NOT EXISTS link_status(website TEXT PRIMARY KEY, status TEXT, last_outcome TEXT, last_detail TEXT,
        soft_fail_days TEXT, first_failed_at TEXT, last_checked_at TEXT, last_ok_at TEXT);
    CREATE TABLE IF NOT EXISTS suppressions(match_type TEXT, match_value TEXT, reason TEXT, evidence TEXT,
        added_at TEXT, added_by TEXT, PRIMARY KEY(match_type, match_value));
    """)


def root_of(url: str) -> str:
    u = urllib.parse.urlparse(url)
    return f"{u.scheme}://{u.netloc}"


def check(url: str, timeout: int = 20) -> tuple[str, str, str]:
    """Return (outcome, kind, detail): kind is 'ok', 'hard', 'soft' or 'blocked'."""
    try:
        req = urllib.request.Request(url, headers=HEADERS)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            final = r.geturl().lower()
            body = r.read(120_000).decode("utf-8", "replace").lower()
            if any(h in final for h in PARKED_HOSTS) or any(t in body for t in PARKED_TEXT):
                return "parked", "hard", final[:200]
            return f"http {r.status}", "ok", final[:200]
    except urllib.error.HTTPError as e:
        if e.code in (404, 410):
            root = root_of(url)
            if root != url.rstrip("/"):  # a missing page on a live site means the page moved, not that the service is gone
                o, k, d = check(root, timeout)
                if k == "ok":
                    return f"page moved (http {e.code}; site live)", "moved", root
            return f"http {e.code}", "hard", ""
        if e.code in (401, 403, 429):  # refuses automated requests; people get through
            return f"http {e.code}", "blocked", ""
        return f"http {e.code}", "soft", ""
    except urllib.error.URLError as e:
        reason = e.reason
        if isinstance(reason, socket.gaierror):
            return "dns failure", "hard", str(reason)[:200]
        if isinstance(reason, ConnectionRefusedError):
            return "connection refused", "hard", ""
        if isinstance(reason, (ssl.SSLError, ssl.CertificateError)):
            if url.startswith("https://"):  # many small sites have bad certificates but still work over http
                o, k, d = check("http://" + url[8:], timeout)
                if k == "ok":
                    return "ok over http (bad certificate)", "ok", d
            return "tls error", "soft", str(reason)[:200]
        if isinstance(reason, (TimeoutError, socket.timeout)):
            return "timeout", "soft", ""
        return "url error", "soft", str(reason)[:200]
    except (TimeoutError, socket.timeout):
        return "timeout", "soft", ""
    except ConnectionResetError:
        return "connection reset", "soft", ""
    except Exception as e:  # noqa: BLE001 - classify anything else as soft, never archive on it
        return type(e).__name__, "soft", str(e)[:200]


def run_pass(urls, n, workers=8):
    def one(u):
        time.sleep(0.3)
        return (u, *check(u))
    out = {}
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for i, (u, o, k, d) in enumerate(ex.map(one, urls), 1):
            out[u] = (o, k, d)
            if i % 250 == 0:
                print(f"  pass {n}: {i}/{len(urls)}", flush=True)
    return out


JS_APPS = ("activecommunities.com",)  # single-page apps answer 200 for every address; checking them proves nothing


def check_opportunity_links(con, now, gap):
    urls = sorted({u if u.startswith("http") else "https://" + u for (u,) in con.execute(
        "select distinct url from opportunities where is_toronto=1 and url is not null and url!='' "
        "and (kind like 'job posting%' or date is null or date not like '20%' or substr(date,1,10) >= date('now')) "
        "and kind not like 'job posting%'") if u and not any(j in u for j in JS_APPS)})
    print(f"checking {len(urls)} program and event links")
    p1 = run_pass(urls, 1)
    failed = [u for u, (o, k, d) in p1.items() if k not in ("ok", "moved")]
    if failed:
        print(f"{len(failed)} failed; re-checking in {gap} min")
        time.sleep(gap * 60)
    p2 = run_pass(failed, 2, workers=4) if failed else {}
    counts = {}
    for u in urls:
        o, k, d = p2.get(u, p1[u])
        if k == "ok" or p1[u][1] == "ok":
            status = "ok"
        elif "moved" in (k, p1[u][1]):
            status, d = "page moved", d or p1[u][2]
        elif k == "hard" and p1[u][1] == "hard":
            status = "dead"
        elif "blocked" in (k, p1[u][1]):
            status = "blocked"
        else:
            status = "unreachable"
        counts[status] = counts.get(status, 0) + 1
        con.execute("INSERT INTO link_checks VALUES(?,?,?,?,?,?)", (u, now, 1, o, k, d))
        con.execute("INSERT INTO link_status(website, status, last_outcome, last_detail, last_checked_at) VALUES(?,?,?,?,?) "
                    "ON CONFLICT(website) DO UPDATE SET status=excluded.status, last_outcome=excluded.last_outcome, "
                    "last_detail=excluded.last_detail, last_checked_at=excluded.last_checked_at", (u, status, o, d, now))
    con.commit()
    print(f"done: {counts}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--gap", type=float, default=10, help="minutes between pass 1 and the re-check of failures")
    ap.add_argument("--soft-runs", type=int, default=3, help="separate days of soft failure before a site counts as dead")
    ap.add_argument("--toronto-only", action="store_true")
    ap.add_argument("--restore", help="remove a website from the suppression list")
    ap.add_argument("--opportunities", action="store_true",
                    help="check links of upcoming programs, events and mentoring (the portal hides dead ones and sends moved pages to the homepage)")
    ap.add_argument("--recheck-404", action="store_true",
                    help="re-check sites marked dead for 404/410 against their homepage; lift wrong suppressions")
    a = ap.parse_args()
    con = sqlite3.connect(DB)
    setup(con)
    now = dt.datetime.now().isoformat(timespec="seconds")
    if a.restore:
        n = con.execute("DELETE FROM suppressions WHERE match_type='website' AND match_value=?", (a.restore,)).rowcount
        con.execute("UPDATE link_status SET status='restored by hand' WHERE website=?", (a.restore,))
        con.commit()
        print(f"restored {a.restore} ({n} suppression removed); run normalize.py to bring its listings back")
        return
    if a.recheck_404:
        rows = con.execute("select website from link_status where status='dead' and last_outcome like 'http 4%'").fetchall()
        print(f"re-checking {len(rows)} dead 404/410 sites against their homepages")
        def one(u):
            time.sleep(0.3)
            return u, check(u)
        moved = 0
        with ThreadPoolExecutor(max_workers=8) as ex:
            for u, (o, k, d) in ex.map(lambda r: one(r[0]), rows):
                con.execute("INSERT INTO link_checks VALUES(?,?,?,?,?,?)", (u, now, 3, o, k, d))
                if k in ("moved", "ok"):
                    moved += 1
                    con.execute("UPDATE link_status SET status=?, last_outcome=?, last_detail=? WHERE website=?",
                                ("page moved" if k == "moved" else "ok", o, d, u))
                    con.execute("DELETE FROM suppressions WHERE match_type='website' AND match_value=? AND added_by='check_links.py'", (u,))
        con.commit()
        print(f"done: {moved} reclassified as page moved / ok and un-suppressed; {len(rows) - moved} stay dead")
        return
    if a.opportunities:
        check_opportunity_links(con, now, a.gap)
        return
    where = "and is_toronto=1" if a.toronto_only else ""
    urls = sorted({u for (u,) in con.execute(f"select distinct website from services where website like 'http%' {where}")})
    already = {u for (u,) in con.execute("select match_value from suppressions where match_type='website'")}
    urls = [u for u in urls if u not in already]
    print(f"pass 1: checking {len(urls)} websites")
    p1 = run_pass(urls, 1)
    failed = [u for u, (o, k, d) in p1.items() if k not in ("ok", "moved")]
    print(f"pass 1 done: {len(failed)} failed; waiting {a.gap} min before re-checking them")
    time.sleep(a.gap * 60)
    p2 = run_pass(failed, 2, workers=4) if failed else {}
    today = dt.date.today().isoformat()
    dead = []
    for u in urls:
        o1, k1, d1 = p1[u]
        o2, k2, d2 = p2.get(u, (o1, k1, d1))
        con.execute("INSERT INTO link_checks VALUES(?,?,?,?,?,?)", (u, now, 1, o1, k1, d1))
        if u in p2:
            con.execute("INSERT INTO link_checks VALUES(?,?,?,?,?,?)", (u, now, 2, o2, k2, d2))
        prev = con.execute("select soft_fail_days, first_failed_at, last_ok_at from link_status where website=?", (u,)).fetchone()
        soft_days = set(filter(None, (prev[0] if prev else "").split(",")))
        first_failed, last_ok = (prev[1], prev[2]) if prev else (None, None)
        if k1 == "ok" or k2 == "ok":
            status, soft_days, first_failed, last_ok = "ok", set(), None, now
        elif "moved" in (k1, k2):
            status, soft_days = "page moved", set()
        elif k1 == "hard" and k2 == "hard":
            status = "dead"
        elif "blocked" in (k1, k2):
            status, soft_days = "blocked", set()
        else:
            soft_days.add(today)
            status = "dead" if len(soft_days) >= a.soft_runs else "unreachable"
        if status != "ok" and not first_failed:
            first_failed = now
        con.execute("INSERT OR REPLACE INTO link_status VALUES(?,?,?,?,?,?,?,?)",
                    (u, status, o2 if u in p2 else o1, d2 if u in p2 else d1, ",".join(sorted(soft_days)), first_failed, now, last_ok))
        if status == "dead":
            dead.append((u, f"{o1} / {o2}"))
    # archive: suppress dead websites (normalize.py decides per source whether to remove or just flag)
    for u, ev in dead:
        con.execute("INSERT OR IGNORE INTO suppressions VALUES('website',?,?,?,?,?)",
                    (u, "website dead", ev, now, "check_links.py"))
    con.commit()
    summary = con.execute("select status, count(*) from link_status group by 1").fetchall()
    print(f"done. new dead: {len(dead)}; link status totals: {summary}")


if __name__ == "__main__":
    main()
