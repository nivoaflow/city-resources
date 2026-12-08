# Running the directory on Unraid (toronto.lazypandas.net)

```
 PC (Windows)                                   Unraid
 refresh.cmd: collect -> normalize -> jobs      container "city-resources" (python:3.12-slim)
   └─ deploy/sync_to_server.cmd ── copies ──►    /mnt/user/appdata/city-resources/data/city_resources.db
                                                 portal/serve.py on :8765 (read-only use of the database)
                                                 writes submissions.jsonl, feedback.jsonl, suggestions.jsonl there
 Traefik (lazypandas network) ── https://toronto.lazypandas.net ── auth@file (Organizr login) ──► :8765
```

- Only the website runs on the server. The data pipeline stays on the PC, where it already runs weekly.
- The site reloads its search index by itself when a new database arrives (it watches `meta.built_at`).
- Behind the Organizr login for now. To make it public, remove `auth@file` from the router's middlewares
  in `docker-compose.yml` and run `docker compose up -d` again. Do that only once the privacy notice and terms
  are filled in and someone is reviewing submissions.

## Set up (once)

1. Source: `Z:\appdata\city-resources-src` (= `/mnt/user/appdata/city-resources-src`), copied from the PC.
2. Data: run `deploy\sync_to_server.cmd` on the PC; it creates `Z:\appdata\city-resources\data` and copies the
   database there.
3. In the Unraid terminal:
   ```bash
   cd /mnt/user/appdata/city-resources-src/deploy
   docker compose -p city-resources up -d --build
   docker logs -f city-resources     # "City Resources portal on http://0.0.0.0:8765"
   ```
4. Open https://toronto.lazypandas.net (sign in to Organizr first).

## Reviewing submissions on the server

Submissions are written on the server, so review them there:
```bash
docker exec -it city-resources python -I review_submissions.py list
docker exec -it city-resources python -I review_submissions.py show R-ABC123
```
Approving copies a submission into the database, so approve on the PC copy (after copying
`submissions.jsonl` back from `Z:\appdata\city-resources\data`) and let the next rebuild and sync carry it over.

## Update the website code

Copy the changed files to `Z:\appdata\city-resources-src`, then on Unraid:
`cd /mnt/user/appdata/city-resources-src/deploy && docker compose -p city-resources up -d --build`
