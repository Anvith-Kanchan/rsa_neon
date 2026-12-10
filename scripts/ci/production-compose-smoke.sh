#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"
SECRET_DIR="$(mktemp -d)"
ENV_FILE="$SECRET_DIR/compose.env"
ADMIN_TOKEN="ci-production-admin-token-0123456789-abcdefghijklmnopqrstuvwxyz"
API_DB_PASSWORD="$(openssl rand -hex 32)"
OUTBOX_DB_PASSWORD="$(openssl rand -hex 32)"
EVENT_WORKER_DB_PASSWORD="$(openssl rand -hex 32)"
MIGRATOR_DB_PASSWORD="$(openssl rand -hex 32)"
BOOTSTRAP_PASSWORD="$(openssl rand -hex 32)"
API_REDIS_PASSWORD="$(openssl rand -hex 32)"
OUTBOX_REDIS_PASSWORD="$(openssl rand -hex 32)"
EVENT_WORKER_REDIS_PASSWORD="$(openssl rand -hex 32)"

cleanup() {
  status=$?
  dc=(docker compose --env-file "$ENV_FILE" -f docker-compose.yml -f docker-compose.production.yml)
  if [ "$status" -ne 0 ]; then
    "${dc[@]}" logs --no-color || true
  fi
  "${dc[@]}" down --volumes --remove-orphans || true
  rm -rf "$SECRET_DIR"
  exit "$status"
}
trap cleanup EXIT

put_secret() {
  printf '%s' "$2" > "$SECRET_DIR/$1"
  chmod 444 "$SECRET_DIR/$1"
}
put_secret postgres-bootstrap-password "$BOOTSTRAP_PASSWORD"
put_secret api-db-password "$API_DB_PASSWORD"
put_secret outbox-db-password "$OUTBOX_DB_PASSWORD"
put_secret event-worker-db-password "$EVENT_WORKER_DB_PASSWORD"
put_secret migrator-db-password "$MIGRATOR_DB_PASSWORD"
put_secret api-database-url "postgresql+psycopg://rsa_api:$API_DB_PASSWORD@postgres:5432/rsa_neon"
put_secret migration-database-url "postgresql+psycopg://rsa_migrator:$MIGRATOR_DB_PASSWORD@postgres:5432/rsa_neon"
put_secret outbox-database-url "postgresql+psycopg://rsa_outbox:$OUTBOX_DB_PASSWORD@postgres:5432/rsa_neon"
put_secret event-worker-database-url "postgresql+psycopg://rsa_event_worker:$EVENT_WORKER_DB_PASSWORD@postgres:5432/rsa_neon"
put_secret api-redis-url "redis://rsa_api:$API_REDIS_PASSWORD@redis:6379/0"
put_secret outbox-redis-url "redis://rsa_outbox:$OUTBOX_REDIS_PASSWORD@redis:6379/0"
put_secret event-worker-redis-url "redis://rsa_event_worker:$EVENT_WORKER_REDIS_PASSWORD@redis:6379/0"
put_secret api-redis-password "$API_REDIS_PASSWORD"
ADMIN_HASH="$(printf '%s' "$ADMIN_TOKEN" | sha256sum | cut -d' ' -f1)"
EXPIRY="$(date -u -d '+30 days' +%Y-%m-%dT%H:%M:%SZ)"
put_secret api-tokens.json "{\"tokens\":[{\"token_id\":\"ci-prod-admin\",\"token_hash\":\"$ADMIN_HASH\",\"role\":\"admin\",\"subject\":\"ci-production-admin\",\"expires_at\":\"$EXPIRY\"}]}"
cat > "$SECRET_DIR/redis-users.acl" <<EOF
user default off
user rsa_api on >$API_REDIS_PASSWORD ~rsa:* +ping +get +setex +del +incr +zremrangebyscore +zadd +zcard +expire +multi +exec +discard +xread +xrange +xrevrange +xinfo|stream +xlen +xpending +client|setinfo
user rsa_outbox on >$OUTBOX_REDIS_PASSWORD ~rsa:events:* +ping +xadd +client|setinfo
user rsa_event_worker on >$EVENT_WORKER_REDIS_PASSWORD ~rsa:events:* ~rsa:cache:request:* ~rsa:cache:partners:list +ping +del +xgroup|create +xreadgroup +xautoclaim +xack +xpending +xadd +client|setinfo
EOF
chmod 444 "$SECRET_DIR/redis-users.acl"

cat > "$ENV_FILE" <<EOF
REQUIREMENTS_FILE=requirements-ci.txt
EMBEDDING_PROVIDER=hash
EMBEDDING_MODEL_REVISION=1110a243fdf4706b3f48f1d95db1a4f5529b4d41
EMBEDDING_DIMENSIONS=384
LLM_PROVIDER=none
RSA_POSTGRES_BOOTSTRAP_PASSWORD_FILE=$SECRET_DIR/postgres-bootstrap-password
RSA_API_DB_PASSWORD_FILE=$SECRET_DIR/api-db-password
RSA_OUTBOX_DB_PASSWORD_FILE=$SECRET_DIR/outbox-db-password
RSA_EVENT_WORKER_DB_PASSWORD_FILE=$SECRET_DIR/event-worker-db-password
RSA_MIGRATOR_DB_PASSWORD_FILE=$SECRET_DIR/migrator-db-password
RSA_API_DATABASE_URL_FILE=$SECRET_DIR/api-database-url
RSA_MIGRATION_DATABASE_URL_FILE=$SECRET_DIR/migration-database-url
RSA_OUTBOX_DATABASE_URL_FILE=$SECRET_DIR/outbox-database-url
RSA_EVENT_WORKER_DATABASE_URL_FILE=$SECRET_DIR/event-worker-database-url
RSA_API_REDIS_URL_FILE=$SECRET_DIR/api-redis-url
RSA_OUTBOX_REDIS_URL_FILE=$SECRET_DIR/outbox-redis-url
RSA_EVENT_WORKER_REDIS_URL_FILE=$SECRET_DIR/event-worker-redis-url
RSA_API_REDIS_PASSWORD_FILE=$SECRET_DIR/api-redis-password
RSA_API_TOKENS_JSON_FILE=$SECRET_DIR/api-tokens.json
RSA_REDIS_ACL_FILE=$SECRET_DIR/redis-users.acl
EOF

dc=(docker compose --env-file "$ENV_FILE" -f docker-compose.yml -f docker-compose.production.yml)
"${dc[@]}" config -q
"${dc[@]}" up --build -d

ready=0
for attempt in $(seq 1 90); do
  if "${dc[@]}" exec -T api curl --fail --silent http://127.0.0.1:8000/api/v1/health/live >/dev/null; then
    ready=1
    break
  fi
  sleep 4
done
test "$ready" = "1"

"${dc[@]}" exec -T -e CI_ADMIN_TOKEN="$ADMIN_TOKEN" api python - <<'PY'
import os
import requests

base = "http://127.0.0.1:8000"
headers = {"Authorization": "Bearer " + os.environ["CI_ADMIN_TOKEN"]}
session = requests.get(base + "/api/v1/session", headers=headers, timeout=10)
assert session.status_code == 200, session.text
assert session.json()["role"] == "admin"
assert session.json()["demo_tools_enabled"] is False
assert session.json()["demo_reset_enabled"] is False
readiness = requests.get(base + "/api/v1/health/ready", headers=headers, timeout=10)
assert readiness.status_code == 200, readiness.text
assert readiness.json()["dependencies"]["postgres"]["status"] == "up"
assert readiness.json()["dependencies"]["redis"]["status"] == "up"
analytics = requests.get(base + "/api/v1/analytics/overview", headers=headers, timeout=10)
assert analytics.status_code == 200, analytics.text
assert analytics.headers.get("Cache-Control") == "no-store"
demo = requests.get(base + "/api/v1/analytics/demo", headers=headers, timeout=10)
assert demo.status_code == 404, demo.text
assert session.headers.get("Strict-Transport-Security", "").startswith("max-age=31536000")
assert session.headers.get("X-Content-Type-Options") == "nosniff"
csp = session.headers.get("Content-Security-Policy", "")
assert "frame-src 'none'" in csp and "worker-src 'none'" in csp
print("Production authentication, readiness, CSP/HSTS, analytics and demo isolation passed.")
PY

echo "Checking effective PostgreSQL table grants..."
grants="$("${dc[@]}" exec -T postgres psql -U postgres -d rsa_neon -Atc "SELECT concat_ws(',', has_table_privilege('rsa_api','assistance_requests','INSERT'), has_table_privilege('rsa_api','assistance_requests','DELETE'), has_table_privilege('rsa_api','service_partners','UPDATE'), has_table_privilege('rsa_api','event_outbox','UPDATE'), has_table_privilege('rsa_outbox','event_outbox','UPDATE'), has_table_privilege('rsa_outbox','assistance_requests','SELECT'), has_table_privilege('rsa_event_worker','assistance_requests','SELECT'), has_table_privilege('rsa_event_worker','assistance_requests','UPDATE'), has_table_privilege('rsa_event_worker','event_outbox','UPDATE'), has_table_privilege('rsa_event_worker','processed_events','INSERT'), has_table_privilege('rsa_event_worker','knowledge_chunks','INSERT'))")"
echo "Effective grants: $grants"
expected_grants="t,f,f,f,t,f,t,f,f,t,t" # psql renders booleans as t/f with -At
if [ "$grants" != "$expected_grants" ]; then
  echo "Expected grants: $expected_grants" >&2
  echo "Actual grants:   $grants" >&2
  echo "Runtime role memberships:" >&2
  "${dc[@]}" exec -T postgres psql -U postgres -d rsa_neon -c "SELECT member.rolname AS member, role.rolname AS granted_role, membership.admin_option FROM pg_auth_members membership JOIN pg_roles role ON role.oid = membership.roleid JOIN pg_roles member ON member.oid = membership.member;" >&2
  echo "Relevant ACLs:" >&2
  "${dc[@]}" exec -T postgres psql -U postgres -d rsa_neon -c "SELECT grantee, table_name, privilege_type FROM information_schema.role_table_grants WHERE grantee IN ('rsa_api','rsa_api_runtime','rsa_outbox','rsa_outbox_runtime','rsa_event_worker','rsa_event_worker_runtime') ORDER BY grantee, table_name, privilege_type;" >&2
  exit 1
fi

api_user="$("${dc[@]}" exec -T api python -c "from sqlalchemy import create_engine,text; from app.config import Settings; s=Settings.from_env(); e=create_engine(s.database_url); c=e.connect(); print(c.execute(text('SELECT current_user')).scalar()); c.close(); e.dispose()")"
outbox_user="$("${dc[@]}" exec -T outbox-publisher python -c "from sqlalchemy import create_engine,text; from app.config import Settings; s=Settings.from_env(); e=create_engine(s.database_url); c=e.connect(); print(c.execute(text('SELECT current_user')).scalar()); c.close(); e.dispose()")"
worker_user="$("${dc[@]}" exec -T event-worker python -c "from sqlalchemy import create_engine,text; from app.config import Settings; s=Settings.from_env(); e=create_engine(s.database_url); c=e.connect(); print(c.execute(text('SELECT current_user')).scalar()); c.close(); e.dispose()")"
echo "Runtime database identities: api=$api_user outbox=$outbox_user event-worker=$worker_user"
test "$api_user" = "rsa_api"
test "$outbox_user" = "rsa_outbox"
test "$worker_user" = "rsa_event_worker"

echo "Checking worker container state..."
"${dc[@]}" ps
services="$("${dc[@]}" ps --status running --services)"
printf 'Running services: %s\n' "$services"
printf '%s\n' "$services" | grep -qx outbox-publisher
printf '%s\n' "$services" | grep -qx event-worker
echo "Production role separation, DB grants, Redis ACL connectivity and Compose runtime checks passed."
