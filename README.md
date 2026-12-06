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
| Jobs | Job Bank (monthly, Ontario), employer ATS boards (Greenhouse, Lever, Ashby, Recruitee, Workable, SmartRecruiters, Personio; `--ats-full` for ~15k boards), City of Toronto jobs, Adzuna and Jooble (keys in `.env`, results cached), freehire postings (research only) |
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
| `raw_*` | Each source as downloaded (column names normalised) |

## Licences and reuse

- Government open data (City of Toronto, Ontario, Canada, StatCan): open government licences – attribute the publisher.
- Food bank, legal clinic and government-office locators: public web content, **not** open-licensed. Ask the publisher before reusing it in a product.
- Employer job boards: link to the employer's posting. The `--ats-full` board list comes from openroles' tenant files (CC BY-SA 4.0), used only to discover board names.
- freehire: counts only; its keyless API is for non-commercial use.
- Files in `data/raw/` are downloaded third-party content; treat them as data, not code.
