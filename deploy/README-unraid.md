# Running the directory on Unraid (toronto.lazypandas.net)

Everything runs on Unraid. No PC is involved.

```
 /mnt/user/appdata/city-resources-src            the project: code, git history, data/ (raw sources, the working
                                                 database, readings, logs), .env (API keys)

 container "city-resources-worker"               scheduler.py runs refresh.py on Toronto time:
   project folder at /app                          daily 07:30   shelter occupancy, rebuild, publish, backup
                                                   weekly Sun 03:00  all sources, website reading, rebuild, publish
                                                   monthly 1st 04:00 hospitals, job boards, link check, rebuild,
                                                                     publish, websites fetched for reading
   publishes city_resources.db ──────────────►  /mnt/user/appdata/city-resources/data   (mounted at /publish)
   backs that folder up ─────────────────────►  /mnt/user/backups/city-resources       (14 days, on the array)

 container "city-resources"                      portal/serve.py on :8765, page served from the project's portal/
   /mnt/user/appdata/city-resources/data         reads the published database; writes er_history.db,
                                                 submissions.jsonl, feedback.jsonl, suggestions.jsonl;
                                                 applies the privacy deletion schedule every day
 Traefik (lazypandas network) ── https://toronto.lazypandas.net ── auth@file (Organizr login) ──► :8765
```

- The site reloads its search index by itself when a new database is published (it watches `meta.built_at`).
- Behind the Organizr login for now. To make it public, remove `auth@file` from the router's middlewares
  in `docker-compose.yml` and run `docker compose up -d` again. Do that only once the privacy notice and terms
  are filled in and someone is reviewing submissions.

## Alerts

Every 30 minutes the host runs `deploy/health_check.sh` (`/boot/config/plugins/dynamix/city-resources-health.cron`):
both containers up, and `health.py` in the worker (last runs without failed steps, runs on time, database built in
the last 30 hours, emergency waits recorded in the last hour, a backup in the last 2 days, the City's shelter feed
at most 4 days old). A problem sends an Unraid notification (through whatever agents are set up), again once a day
while it lasts, and an "all is well again" when it clears. Log: `/mnt/user/appdata/city-resources/health_state/health.log`.

## Start or update

```bash
cd /mnt/user/appdata/city-resources-src/deploy
docker compose -p city-resources up -d --build
docker logs -f city-resources          # "City Resources portal on http://0.0.0.0:8765"
docker logs -f city-resources-worker   # "scheduler started; last runs ..."
```
A change to the page (`portal/index.html`) is live at once. A change to `portal/serve.py` or `portal/er_live.py`
needs `docker restart city-resources`. A change to the pipeline is used by the worker's next run.

## Run something by hand

```bash
docker exec city-resources-worker python -I refresh.py daily      # or weekly, monthly
docker exec city-resources-worker python -I normalize.py          # rebuild only (then refresh.py publishes)
tail -f /mnt/user/appdata/city-resources-src/data/refresh.log
```

## Reviewing submissions

```bash
docker exec -it city-resources-worker python -I review_submissions.py list
docker exec -it city-resources-worker python -I review_submissions.py show R-ABC123
docker exec -it city-resources-worker python -I review_submissions.py approve R-ABC123 --verified "how you checked"
```
The worker reads what people sent from the website's data folder (`SITE_DATA=/publish`). Approvals go into the
working database and show on the site after the next rebuild and publish.

## Git

The repository is the project folder. On Unraid:
```bash
cd /mnt/user/appdata/city-resources-src
git -c safe.directory='*' status
git -c safe.directory='*' push origin main     # to github.com/nivoaflow/city-resources
chown -R nobody:users .git                     # git runs as root here; the containers run as 99:100
```
Pushing uses a deploy key that can write to this one repository only:
`/mnt/user/appdata/city-resources/git/id_ed25519` (outside both containers; GitHub's host key is pinned in
`known_hosts` next to it), set in the repo's `core.sshCommand`. To revoke it: the repository's Settings, Deploy keys.
