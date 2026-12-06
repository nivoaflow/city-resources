# City Resources – open data collection

Collects public data for the Community Resource & Opportunity Network (Toronto) into one SQLite database and builds a dashboard over it. **211 data is not used** (project decision, Dec 2026).

```
python -I collect.py                 # all sources (~5 min)
python -I collect.py --ats-full      # + every live employer job board (~15k boards, ~1 h)
python -I collect.py --only city_jobs,food_dailybread   # refresh selected sources
python -I collect.py --list          # source ids
python -I normalize.py               # build services, opportunities, coverage, claims
python -I build_dashboard.py         # write dashboard.html (#light / #dark force a theme)
```

Options: `--jobbank-months N` (Job Bank history, default 6), `--skip ids`, `--include-211` (adds the City's 2012–16 211 extract; off by default).

Requires Python 3.10+ with `pandas` and `openpyxl`.

## Keyed job APIs

Adzuna, Jooble and Careerjet are wired but need your own keys. Copy `.env.example` to `.env`, fill in the keys, and re-run `collect.py --only adzuna_toronto,jooble_toronto,careerjet_toronto`. Without keys they are recorded as `skipped`.

## What is collected

| Area | Sources |
| --- | --- |
| Jobs | Job Bank (monthly, Ontario), employer ATS boards (Greenhouse, Lever, Ashby, Recruitee, Workable, SmartRecruiters, Personio), City of Toronto jobs, freehire counts; Adzuna / Jooble / Careerjet with keys |
| Programs | City recreation courses and drop-ins, Toronto Public Library events, Ontario college programs, City youth hiring |
| Food | Daily Bread food banks (hours), Feed Ontario members, North York Harvest agencies |
| Housing | Daily shelter occupancy & capacity, shelter system flow, Central Intake calls |
| Legal / government | Community legal clinics (CLEO), ServiceOntario, Service Canada |
| Health / education | StatCan ODHF (2020) and ODEF facilities |
| Community | Libraries, community centres, recreation locations, child care, EarlyON, settlement agencies |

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
