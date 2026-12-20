#!/usr/bin/env bash
# Daily backup of the front desk database, keeps 14 days. Add to cron:
#   15 3 * * * /opt/ai-front-desk/deploy/backup.sh
set -euo pipefail
cd "$(dirname "$0")/.."
umask 077
mkdir -p backups
file="backups/frontdesk-$(date +%F).sql.gz"
docker compose exec -T db pg_dump -U frontdesk --clean --if-exists frontdesk | gzip > "$file.tmp"
mv "$file.tmp" "$file"                # a failed dump never replaces a good one
find backups -name 'frontdesk-*.sql.gz' -mtime +14 -delete
echo "Saved $file. Restore with: gunzip -c $file | docker compose exec -T db psql -U frontdesk frontdesk"
