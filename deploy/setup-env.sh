#!/usr/bin/env bash
set -euo pipefail

ENV_FILE="${1:?Supply the destination env file}"
TEMPLATE="${2:?Supply the configuration template}"
test -f "$TEMPLATE"
umask 077

mkdir -p "$(dirname "$ENV_FILE")"
if [ -L "$ENV_FILE" ]; then
  echo "Refusing a symlink configuration file" >&2
  exit 1
fi
if [ -f "$ENV_FILE" ]; then
  chmod 600 "$ENV_FILE"
  echo "Existing configuration preserved: $ENV_FILE"
  exit 0
fi

export DJANGO_SECRET_KEY="${DJANGO_SECRET_KEY:-$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')}"
export POSTGRES_PASSWORD="${POSTGRES_PASSWORD:-$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')}"
export POSTGRES_USER="${POSTGRES_USER:-app}" POSTGRES_DB="${POSTGRES_DB:-app}"
export DJANGO_ALLOWED_HOSTS="${DJANGO_ALLOWED_HOSTS:-localhost,127.0.0.1}"
export REDIS_URL="${REDIS_URL:-redis://redis:6379/0}"
export MONITOR_SITE_NAME="${MONITOR_SITE_NAME:-Application}"
export SITE_ADMIN_EMAIL="${SITE_ADMIN_EMAIL:-}"
export DJANGO_DEFAULT_FROM_EMAIL="${DJANGO_DEFAULT_FROM_EMAIL:-app@localhost}"
export DJANGO_EMAIL_HOST="${DJANGO_EMAIL_HOST:-}"
export RELEASE_DEPLOYED_AT="${RELEASE_DEPLOYED_AT:-$(date -u +%Y-%m-%dT%H:%M:%S%z)}"

configuration="$(python3 -c 'import os, sys; from pathlib import Path; from string import Template; print(Template(Path(sys.argv[1]).read_text()).substitute(os.environ), end="")' "$TEMPLATE")"
set -o noclobber
printf '%s\n' "$configuration" > "$ENV_FILE"
echo "Created private configuration: $ENV_FILE"
