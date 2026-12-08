# City Resources – open data collection

Collects public data for the Community Resource & Opportunity Network (Toronto) into one SQLite database and builds a dashboard over it. **211 data is not used** (project decision, Dec 2026).

```
python -I collect.py                 # all sources (~5 min)
python -I collect.py --ats-full      # + every live employer job board (~15k boards, ~1 h)
python -I collect.py --only city_jobs,food_dailybread   # refresh selected sources
python -I collect.py --list          # source ids
python -I normalize.py               # build services, opportunities, coverage, claims; geocode + dedupe
python -I enrich_hours.py            # optional: read hours from agencies' own websites (robots.txt respected)
python -I normalize.py               # re-run to merge those hours
python -I build_dashboard.py         # write dashboard.html (#light / #dark force a theme)
```

Options: `--jobbank-months N` (Job Bank history, default 6), `--skip ids`, `--include-211` (adds the City's 2012–16 211 extract; off by default).

Requires Python 3.10+ with `pandas` and `openpyxl`.

## Keyed job APIs

Keys live in `.env` (never committed; template in `.env.example`). Adzuna's testing plan allows 25 calls in total and Jooble's quota is unpublished, so both loaders cache their results in `data/raw/` and only call the API again when `ADZUNA_REFRESH=1` / `JOOBLE_REFRESH=1`. Careerjet runs once `CAREERJET_AFFID` and `CAREERJET_USER_IP` are set.

## What is collected

| Area | Sources |
| --- | --- |
| Jobs | Job Bank (monthly, Ontario), employer ATS boards (Greenhouse, Lever, Ashby, Recruitee, Workable, SmartRecruiters, Personio, BambooHR, Breezy, Pinpoint, Rippling, Manatal, Teamtailor; `--ats-known` re-reads boards that had Canadian roles, `--ats-add <platforms>` adds a platform's boards, `--ats-full` crawls all ~45k), City of Toronto jobs, Adzuna and Jooble (keys in `.env`, results cached), freehire postings |
| Employment services | Employment Ontario providers from WCG (eoworks.ca, current), ODSP Employment Supports providers |
| Training & programs | Ontario college programs, Indigenous Institute programs, security-guard and Working at Heights training providers, City recreation courses and drop-ins, library events, City events calendar, Seniors Active Living Centres |
| Food | Daily Bread food banks (hours), Feed Ontario members, North York Harvest agencies |
| Housing | Daily shelter occupancy & capacity, subsidized housing buildings, public washrooms, shelter flow, Central Intake calls |
| Mental health & addictions | RAAM clinics, Youth Wellness Hubs, supervised consumption sites, City crisis/support lines, child & youth mental health services (2019) |
| Disability & income | ODSP / Ontario Works / ACSD offices (Ontario office finder), Service Canada centres |
| Legal / government | Community legal clinics (CLEO), ServiceOntario |
| Health | General hospitals (Ontario, current), publicly funded physiotherapy, StatCan ODHF (2020) |
| Indigenous | City list of Indigenous organizations (2020), Indigenous Healthy Babies Healthy Children, Indigenous Institute programs; keyword tagging across all sources |
| Community | Libraries, community centres, recreation locations, free Wi-Fi sites, child care, EarlyON (Toronto, with hours), settlement agencies, StatCan ODEF |
| Reference | City of Toronto address points (used to add coordinates) |

Not used: 211 and 211-derived sources (FEATS, thehealthline.ca, ontario.ca Employment Ontario location pages); openroles' published data (its robots.txt disallows it; we read the same employer boards directly).

## Dead websites: flag, archive, keep out

`python -I check_links.py --toronto-only` checks every agency website twice (default 10 minutes apart).

- **Dead** = a hard failure on both checks: the domain no longer resolves, connection refused, 404/410, or a parked / for-sale page. Timeouts, blocks (401/403/429), TLS and server errors only mark a site **unreachable**; it becomes dead after failing on 3 separate days (`--soft-runs`).
- Dead sites go on a permanent suppression list (`suppressions` table). On every `normalize.py` run, listings from website-dependent sources (Navigi, old provider lists, directories) whose site is suppressed are moved to `services_archived`; listings from current official sources are kept and flagged `website broken`. Because the filter runs on every rebuild, archived listings stay out even when a source is re-downloaded.
- Restore a site by hand: `python -I check_links.py --restore https://example.org`, then `python -I normalize.py`.

## Database: `data/city_resources.db`

| Table | What it holds |
| --- | --- |
| `sources` | Every source: publisher, licence, URLs, rows, status (`loaded` / `skipped` / `failed`) |
| `source_freshness` | Oldest/newest record date per source and a freshness band |
| `services` | Unified service locations with hours, phone, coordinates where published |
| `opportunities` | Current jobs, courses, programs and events |
| `need_coverage` | Per need category: what public data covers in Toronto |
| `gap_claims` | The research report's gap claims checked against the data |
| `external_sources` | Job/directory APIs and open-source projects evaluated |
| `access_attempts` | Routes that are blocked, keyed, excluded (211-derived) or not public |
| `provenance` | Where each source's own data comes from; whether it is 211-derived |
| `link_status`, `link_checks` | Website health per site, and every check made |
| `suppressions` | Permanent list of dead websites / records kept out of `services` |
| `services_archived` | Listings removed because their website is dead, with the reason |
| `web_hours` | Hours read from agencies' own websites (verify before use) |
| `raw_*` | Each source as downloaded (column names normalised) |

## Licences and reuse

- Government open data (City of Toronto, Ontario, Canada, StatCan): open government licences – attribute the publisher.
- Food bank, legal clinic and government-office locators: public web content, **not** open-licensed. Ask the publisher before reusing it in a product.
- Employer job boards: link to the employer's posting. The `--ats-full` board list comes from openroles' tenant files (CC BY-SA 4.0), used only to discover board names.
- freehire: counts only; its keyless API is for non-commercial use.
- Files in `data/raw/` are downloaded third-party content; treat them as data, not code.

## Portal

A local search portal for counsellors, plus a stats page, served from the database (read-only, standard library only):

    python -I portal/serve.py        # then open http://127.0.0.1:8765

- **Find help**: search Toronto services by need, words and distance from a street address (City address points);
  each result shows its source, date, licence ("open data" or "ask before reuse") and any website problem.
  Add results to a **referral slip** and print or copy it for the client. The slip stays in the browser.
- **Jobs & programs**: postings (newest first) and upcoming programs/events (next session first; repeating
  sessions are collapsed). freehire postings are excluded because they are research-only.
- **Data & stats**: coverage by need, jobs by source, Job Bank by month, shelter occupancy, website health and
  every source with its freshness and 211 status.
