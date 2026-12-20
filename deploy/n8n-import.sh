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
echo "Done. Open n8n, fill in the Settings step of each workflow and choose your Google, Telegram and email logins."
