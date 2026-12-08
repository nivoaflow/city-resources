#!/bin/bash
# City Resources health check, run on the Unraid host every 30 minutes
# (/boot/config/plugins/dynamix/city-resources-health.cron).
# Checks that both containers are up and asks the worker (health.py) whether the refreshes, the published database,
# the emergency waits and the backups are fresh. Sends an Unraid notification (whatever agents are set up there:
# email, Discord, push...) when a problem appears, again once a day while it lasts, and once when all is well again.

STATE=/mnt/user/appdata/city-resources/health_state
NOTIFY=/usr/local/emhttp/webGui/scripts/notify
mkdir -p "$STATE"

problems=""
for c in city-resources city-resources-worker; do
  st=$(docker inspect -f '{{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{end}}' "$c" 2>/dev/null)
  case "$st" in
    "running healthy"|"running ") ;;
    *) problems+="Container $c is ${st:-missing}."$'\n' ;;
  esac
done
if docker inspect -f '{{.State.Running}}' city-resources-worker 2>/dev/null | grep -q true; then
  out=$(timeout 120 docker exec city-resources-worker python -I health.py 2>&1) || out+=$'\n'"health.py did not finish."
  [ -n "$out" ] && problems+="$out"$'\n'
fi
problems=$(printf '%s' "$problems" | sed '/^$/d')

now=$(date +%s)
last_sent=$(cat "$STATE/last_sent" 2>/dev/null || echo 0)
last_text=$(cat "$STATE/last_text" 2>/dev/null)
if [ -n "$problems" ]; then
  if [ "$problems" != "$last_text" ] || [ $((now - last_sent)) -ge 86400 ]; then
    "$NOTIFY" -e "City Resources" -s "City Resources: something needs a look" \
      -d "$(printf '%s' "$problems" | head -c 900)" -i "warning"
    echo "$now" > "$STATE/last_sent"
    printf '%s' "$problems" > "$STATE/last_text"
  fi
elif [ -n "$last_text" ]; then
  "$NOTIFY" -e "City Resources" -s "City Resources: all is well again" \
    -d "The refreshes, the website's database, the emergency waits and the backups are fresh." -i "normal"
  rm -f "$STATE/last_text" "$STATE/last_sent"
fi
printf '%s %s\n' "$(date '+%Y-%m-%d %H:%M')" "${problems:-ok}" | head -c 600 >> "$STATE/health.log"
echo >> "$STATE/health.log"
