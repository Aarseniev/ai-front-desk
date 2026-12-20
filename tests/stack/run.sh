#!/usr/bin/env bash
# Starts the real system (app, Postgres, n8n, Caddy) and checks it end to end. Needs Docker.
set -euo pipefail
cd "$(dirname "$0")/../.."
F=(-f docker-compose.yml -f docker-compose.test.yml)
dc() { docker compose "${F[@]}" "$@"; }
trap 'code=$?; [ $code = 0 ] || { dc ps -a; dc logs --tail 25 app n8n; get http://mail:8025/api/v1/messages; dc cp n8n:/home/node/.n8n/. /tmp/n8ndata >/dev/null; python3 tests/stack/show_errors.py /tmp/n8ndata/database.sqlite; }; exit $code' EXIT
say() { echo "== $*"; }
wait_for() { for _ in $(seq 90); do eval "$1" >/dev/null 2>&1 && return 0; sleep 2; done; echo "TIMEOUT: $1"; return 1; }
in_app() { dc exec -T app python -c "$1"; }
get() { in_app "import urllib.request as u; print(u.urlopen('$1').read().decode())"; }
post_event() { in_app "
import json, os, urllib.request as u, urllib.error as e
r = u.Request('http://n8n:5678/webhook/front-desk-events', json.dumps($1).encode(),
  {'Content-Type': 'application/json', 'X-Frontdesk-Secret': $2})
try: print(u.urlopen(r, timeout=60).status)
except e.HTTPError as x: print(x.code)"; }

bash deploy/setup.sh
sed -i 's/^APP_DOMAIN=.*/APP_DOMAIN=app.localhost/; s/^N8N_DOMAIN=.*/N8N_DOMAIN=n8n.localhost/' .env
bash deploy/setup.sh | grep -q "already exists"
python3 tests/stack/prepare.py
dc up -d --build --quiet-pull

say "the site answers over HTTPS"
wait_for 'curl -skf --resolve app.localhost:443:127.0.0.1 https://app.localhost/healthz | grep -q "\"ok\":true"'
curl -sk --resolve app.localhost:443:127.0.0.1 https://app.localhost/ | grep -q widget.js

say "workflows import and start"
wait_for "get http://n8n:5678/healthz/readiness"
dc exec -T n8n sh -c 'cat > /tmp/t.json; n8n import:credentials --input=/tmp/t.json; rm /tmp/t.json' < tests/stack/out/creds
WORKFLOW_DIR=tests/stack/out bash deploy/n8n-import.sh "${F[@]}"
SECRET="os.environ['N8N_SECRET']"
wait_for "post_event \"{'type':'lead.saved','created_at':1,'data':{'contact':'a@b.co','name':'x'}}\" \"$SECRET\" | grep -qx 200"

say "a wrong secret is refused, an unknown event is an error"
post_event "{'type':'lead.saved','data':{}}" "'wrong'" | grep -qx 403
post_event "{'type':'nonsense','data':{}}" "$SECRET" | grep -qx 500

say "a customer asks for a person: the team gets the chat in Telegram"
curl -skf --resolve app.localhost:443:127.0.0.1 https://app.localhost/api/chat -H 'Content-Type: application/json' \
  -d '{"message":"I want to talk to a human about <b>my_bill & more"}' | grep -q '"handoff":true'
wait_for 'get http://mock/ | grep -q "A customer needs a person"'
get http://mock/ | grep -q "&lt;b>my_bill &amp; more"

say "n8n alerts when a workflow fails"
wait_for 'get http://mock/ | grep -q "Unknown front desk event: nonsense"'

say "Telegram is down: the event waits and arrives later, the failure goes to email"
get http://mock/fail >/dev/null
curl -skf --resolve app.localhost:443:127.0.0.1 https://app.localhost/api/chat -H 'Content-Type: application/json' \
  -d '{"message":"human please, SECOND-CUSTOMER"}' | grep -q '"handoff":true'
wait_for "get http://mail:8025/api/v1/messages | grep -q 'Workflow failed'"
get http://mock/ | grep -q SECOND-CUSTOMER && { echo "should not have arrived yet"; exit 1; }
get http://mock/work >/dev/null
wait_for "get http://mock/ | grep -q SECOND-CUSTOMER"

say "24 hour reminders: by email, or a note to the team when there is no email"
dc exec -T app python - < tests/stack/seed_visits.py
wait_for "get http://mock/ | grep -q 'remind this customer by phone.*Pat Phone'"
wait_for "get http://mail:8025/api/v1/messages | grep -q 'Reminder: '"
get http://mail:8025/api/v1/messages | grep -q eve@example.com

say "data survives a restart, and the backup can be read"
dc restart app db >/dev/null
wait_for 'curl -skf --resolve app.localhost:443:127.0.0.1 https://app.localhost/healthz'
dc exec -T db psql -U frontdesk -Atc "select count(*) from appointments" frontdesk | grep -qx 2
bash deploy/backup.sh && gunzip -c backups/*.sql.gz | grep -q "Eve Email"

say "memory"; docker stats --no-stream --format '{{.Name}} {{.MemUsage}}'
echo "ALL STACK CHECKS PASSED"
