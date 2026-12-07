"""Map points for Toronto listings that have a street address but no coordinates, from OpenStreetMap's Nominatim.

Nominatim's usage policy: at most one request a second, an identifying User-Agent, results cached (never ask
twice), no bulk geocoding. A few hundred addresses, once, fits. Results go to `geo_cache`; normalize.py uses a
result only when it falls inside Toronto. Map data (c) OpenStreetMap contributors, ODbL.

Run after normalize.py:  python -I enrich_geo.py && python -I normalize.py
"""
from __future__ import annotations

import datetime as dt
import json
import sqlite3
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DB = ROOT / "data" / "city_resources.db"
UA = "city-resources-research/0.2 (Toronto help directory; one-off geocoding of a few hundred agency addresses)"
BOX = "-79.64,43.86,-79.11,43.58"  # Toronto


def main():
    con = sqlite3.connect(DB)
    con.execute("CREATE TABLE IF NOT EXISTS geo_cache(query TEXT PRIMARY KEY, latitude REAL, longitude REAL, "
                "display TEXT, status TEXT, fetched_at TEXT)")
    done = {qq for (qq,) in con.execute("select query from geo_cache")}
    rows = con.execute("select distinct address, postal_code from services where is_toronto=1 and coalesce(is_duplicate,0)=0 "
                       "and latitude is null and address glob '*[0-9]*'").fetchall()
    todo = []
    for addr, pc in rows:
        qq = f"{addr}, Toronto, ON{(' ' + pc) if pc else ''}"
        if qq not in done:
            todo.append(qq)
    print(f"{len(todo)} addresses to look up", flush=True)
    for i, qq in enumerate(todo, 1):
        url = ("https://nominatim.openstreetmap.org/search?" +
               urllib.parse.urlencode({"q": qq, "format": "jsonv2", "limit": 1, "countrycodes": "ca",
                                       "viewbox": BOX, "bounded": 1}))
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=30) as r:
                res = json.loads(r.read())
            if res:
                x = res[0]
                row = (qq, float(x["lat"]), float(x["lon"]), x.get("display_name"), "found")
            else:
                row = (qq, None, None, None, "not found")
        except Exception as e:  # noqa: BLE001
            row = (qq, None, None, None, f"error: {type(e).__name__}")
        con.execute("INSERT OR REPLACE INTO geo_cache VALUES(?,?,?,?,?,?)", (*row, dt.datetime.now().isoformat(timespec="seconds")))
        con.commit()
        if i % 25 == 0:
            print(f"  {i}/{len(todo)}", flush=True)
        time.sleep(1.1)
    n = con.execute("select status, count(*) from geo_cache group by 1").fetchall()
    print("done:", n)


if __name__ == "__main__":
    sys.exit(main())
