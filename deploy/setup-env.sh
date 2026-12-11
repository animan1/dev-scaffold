#!/usr/bin/env bash
# setup-env.sh: generate deploy/.env.prod with defaults for local/prod use
# Usage: ./deploy/setup-env.sh
#
# - Generates a strong DJANGO_SECRET_KEY and POSTGRES_PASSWORD by default.
# - Honors existing environment variables if you export them before running:
#     DJANGO_SECRET_KEY=... POSTGRES_PASSWORD=... ./deploy/setup-env.sh
# - Preserves an existing configuration and restricts its permissions.

set -euo pipefail

ENV_FILE="${1:-${PROD_ENV_FILE:-deploy/.env.prod}}"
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

if [ "$#" -eq 2 ]; then
  set -o noclobber
  cat "$2" > "$ENV_FILE"
  echo "Created private configuration: $ENV_FILE"
  exit 0
fi

# Generate a random Django secret key unless provided
if [ -n "${DJANGO_SECRET_KEY:-}" ]; then
  SECRET_KEY="$DJANGO_SECRET_KEY"
else
  SECRET_KEY="$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')"
fi

# Generate a strong Postgres password unless provided
if [ -n "${POSTGRES_PASSWORD:-}" ]; then
  PG_PASSWORD="$POSTGRES_PASSWORD"
else
  PG_PASSWORD="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
fi

# Sensible defaults (override via env if desired)
POSTGRES_USER="${POSTGRES_USER:-app}"
POSTGRES_DB="${POSTGRES_DB:-app}"
DJANGO_ALLOWED_HOSTS="${DJANGO_ALLOWED_HOSTS:-localhost,127.0.0.1}"
REDIS_URL_DEFAULT="${REDIS_URL:-redis://redis:6379/0}"
MONITOR_SITE_NAME="${MONITOR_SITE_NAME:-Application}"
SITE_ADMIN_EMAIL="${SITE_ADMIN_EMAIL:-}"
DJANGO_DEFAULT_FROM_EMAIL="${DJANGO_DEFAULT_FROM_EMAIL:-app@localhost}"
DJANGO_EMAIL_HOST="${DJANGO_EMAIL_HOST:-}"
RELEASE_DEPLOYED_AT="${RELEASE_DEPLOYED_AT:-$(date -u +%Y-%m-%dT%H:%M:%S%z)}"

set -o noclobber
cat > "$ENV_FILE" <<EOF
# Django settings
DJANGO_SECRET_KEY=${SECRET_KEY}
DJANGO_ALLOWED_HOSTS=${DJANGO_ALLOWED_HOSTS}

# Database (Postgres)
POSTGRES_USER=${POSTGRES_USER}
POSTGRES_PASSWORD=${PG_PASSWORD}
POSTGRES_DB=${POSTGRES_DB}
DATABASE_URL=postgresql://\${POSTGRES_USER}:\${POSTGRES_PASSWORD}@db:5432/\${POSTGRES_DB}

# Redis (if enabled)
REDIS_URL=${REDIS_URL_DEFAULT}

# Operational monitoring. The optional external profile overrides
# the notification backend and reads its secret URLs from mounted files.
DEPLOYMENT_ENVIRONMENT=production
RELEASE_DEPLOYED_AT=${RELEASE_DEPLOYED_AT}
MONITOR_SITE_NAME=${MONITOR_SITE_NAME}
MONITOR_NOTIFICATION_BACKEND=email
SITE_ADMIN_EMAIL=${SITE_ADMIN_EMAIL}
DJANGO_DEFAULT_FROM_EMAIL=${DJANGO_DEFAULT_FROM_EMAIL}
DJANGO_EMAIL_BACKEND=django.core.mail.backends.smtp.EmailBackend
DJANGO_EMAIL_HOST=${DJANGO_EMAIL_HOST}
DJANGO_EMAIL_PORT=587
DJANGO_EMAIL_USE_TLS=1
DJANGO_EMAIL_TIMEOUT=10
BACKUP_MAX_AGE_SECONDS=172800
MONITOR_OPERATIONAL_INTERVAL_SECONDS=300
MONITOR_OPERATIONAL_GRACE_SECONDS=600
MONITOR_BACKUP_INTERVAL_SECONDS=86400
MONITOR_BACKUP_GRACE_SECONDS=21600
MONITOR_RESTORE_INTERVAL_SECONDS=604800
MONITOR_RESTORE_GRACE_SECONDS=86400
EOF

echo "✅ Created $ENV_FILE"
echo "   • DJANGO_SECRET_KEY set (hidden)"
echo "   • POSTGRES_PASSWORD set (hidden)"
echo "   • Edit $ENV_FILE to adjust values. Keep it out of version control."
