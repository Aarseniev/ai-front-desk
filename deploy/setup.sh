#!/usr/bin/env bash
# Creates .env with fresh random passwords. Safe to run twice: it never overwrites an .env.
set -euo pipefail
cd "$(dirname "$0")/.."
[ -f .env ] && { echo ".env already exists, nothing changed."; exit 0; }
umask 077
cp .env.example .env
for name in POSTGRES_PASSWORD N8N_ENCRYPTION_KEY N8N_RUNNERS_AUTH_TOKEN N8N_SECRET ADMIN_TOKEN \
            WHATSAPP_VERIFY_TOKEN TELEGRAM_WEBHOOK_SECRET; do
  sed -i "s/^$name=.*/$name=$(openssl rand -hex 24)/" .env
done
mkdir -p secrets
echo "Created .env with new passwords. Now open it and fill in your domains and your Claude API key."
echo "Save a copy of N8N_ENCRYPTION_KEY somewhere safe: without it n8n cannot read its saved logins."
