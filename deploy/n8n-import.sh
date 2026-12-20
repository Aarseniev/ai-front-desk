#!/usr/bin/env bash
# Loads the three workflows and the shared secret into n8n, then switches the workflows on.
# Run again after editing the JSON files. Extra arguments are passed to docker compose (-f ...).
set -euo pipefail
cd "$(dirname "$0")/.."
dir=${WORKFLOW_DIR:-n8n}
secret=$(grep '^N8N_SECRET=' .env | cut -d= -f2-)
[ -n "$secret" ] || { echo "N8N_SECRET is empty. Run deploy/setup.sh first."; exit 1; }
n8n() { docker compose "${args[@]}" exec -T n8n "$@"; }
args=("$@")
wait_ready() {  # "readiness" means the database is set up too, plain /healthz answers too early
  for _ in $(seq 90); do
    n8n wget -qO- http://localhost:5678/healthz/readiness >/dev/null 2>&1 && return 0
    sleep 2
  done
  echo "n8n did not start in time. Look at: docker compose logs n8n"; exit 1
}
wait_ready
# the secret goes in through standard input, so it never shows up in the process list
printf '[{"id":"FrontDeskSecret1","name":"Front desk secret","type":"httpHeaderAuth","data":{"name":"X-Frontdesk-Secret","value":"%s"}}]' "$secret" |
  n8n sh -c 'umask 077; cat > /tmp/c.json; n8n import:credentials --input=/tmp/c.json; r=$?; rm -f /tmp/c.json; exit $r'
for file in "$dir"/3-errors.json "$dir"/1-events.json "$dir"/2-reminders.json; do
  n8n sh -c 'cat > /tmp/w.json; n8n import:workflow --input=/tmp/w.json; r=$?; rm -f /tmp/w.json; exit $r' < "$file"
done
for id in FrontDeskErrors1 FrontDeskEvents1 FrontDeskRemind1; do
  n8n n8n publish:workflow --id=$id
done
docker compose "$@" restart n8n
wait_ready
echo "Done. Open n8n, fill in the Settings step of each workflow and choose your Google, Telegram and email logins."
