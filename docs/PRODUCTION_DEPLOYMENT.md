# Production deployment

Requires Docker Compose v2.24+, a separate TLS reverse proxy/WAF and protected secret files outside the repository.

Create a protected folder such as `C:\\rsa-secrets`. Generate independent random passwords (at least 32 random bytes) for Postgres bootstrap, migrator, API, worker and Redis; URL-encode connection-string passwords.

Create secret files for the bootstrap/migrator/API/outbox/event-worker database passwords; migration/API/outbox/event-worker PostgreSQL URLs; three independent Redis URLs and passwords; Redis ACL; and hash-only API token JSON. Only the API receives the token registry. Keep the host secret directory accessible only to the deployment administrator/root account, but ensure each mounted secret file is readable inside its target container: local-file Compose secrets are bind-mounted and preserve source file permissions. On Linux, a root-owned 0700 parent directory with 0444 files is a practical pattern; on Windows, apply a restrictive NTFS ACL to the parent and grant Docker Desktop access. Never place these files in the repository or a shared directory. Use separate logins in each database URL. Generate the API token registry with `python scripts/generate_api_tokens.py`.

Example Redis ACL file (use different random passwords and Redis URLs for each component):
```text
user default off
user rsa_api on >REPLACE_WITH_API_REDIS_PASSWORD ~rsa:* +ping +get +setex +del +incr +zremrangebyscore +zadd +zcard +expire +multi +exec +discard +xread +xrange +xrevrange +xinfo|stream +xlen +xpending +client|setinfo
user rsa_outbox on >REPLACE_WITH_OUTBOX_REDIS_PASSWORD ~rsa:events:* +ping +xadd +client|setinfo
user rsa_event_worker on >REPLACE_WITH_EVENT_WORKER_REDIS_PASSWORD ~rsa:events:* ~rsa:cache:request:* ~rsa:cache:partners:list +ping +del +xgroup|create +xreadgroup +xautoclaim +xack +xpending +xadd +client|setinfo
```

## Provision real operating data before public traffic

The production profile intentionally does not call `ensure_seed_data()` and does not populate synthetic demo rows. A new production database therefore has an empty policy/partner registry after migrations. Do not run the development seed command against production: it inserts example policies, partner phone numbers and service coverage.

When migrating a legacy SQLite installation, first take a consistent, protected backup of the source database. Keep the file outside the repository and validate it with the migration utility's default dry-run mode. After the report shows no foreign-key or record errors, import using the migration login. With the production Compose services running and before connecting the public reverse proxy, run this from PowerShell:

```powershell
docker compose --env-file .env.production -f docker-compose.yml -f docker-compose.production.yml run --rm --no-deps `
  -v "C:\rsa-import\legacy.db:/data/legacy.db:ro" `
  migrate python scripts/migrate_sqlite_to_postgres.py --sqlite-path /data/legacy.db --dry-run

docker compose --env-file .env.production -f docker-compose.yml -f docker-compose.production.yml run --rm --no-deps `
  -v "C:\rsa-import\legacy.db:/data/legacy.db:ro" `
  migrate python scripts/migrate_sqlite_to_postgres.py --sqlite-path /data/legacy.db --apply
```

The migration service reads the migrator database URL from its mounted secret. It imports the seven supported relational tables in parent-first order and is idempotent for repeated imports. Keep the migration report with the change record, verify policy/partner counts and coverage mappings, and reconcile the imported request/history counts before allowing traffic. This does not migrate the vector index; run the approved knowledge ingestion and HNSW verification procedure after data import.

If no supported SQLite source exists, prepare a reviewed and auditable import process for your actual policy/partner source system before enabling customer intake. This repository does not yet provide a general CSV/ERP import wizard, and empty production tables must not be hidden by synthetic records.

Copy `.env.production.example` to `.env.production`, update paths and protect it. Validate/start:
```powershell
docker compose --env-file .env.production -f docker-compose.yml -f docker-compose.production.yml config -q
docker compose --env-file .env.production -f docker-compose.yml -f docker-compose.production.yml up --build -d
docker compose --env-file .env.production -f docker-compose.yml -f docker-compose.production.yml ps
```

The Postgres bootstrap creates roles and enables pgvector only for a new data volume. For existing volumes, provision equivalent roles/grants manually before switching URLs. The overlay publishes no DB, Redis or API host ports. Join the TLS proxy to `rsa-production-edge` and proxy to `http://api:8000`. Provision TLS first.

The API and event worker join egress for model/provider access; restrict this network through host/cloud firewall policy. DB, Redis, migration and outbox remain on the internal backend network. The outbox publisher receives no API token registry or access to customer request tables. The event worker has read-only access to operational request/history tables and cannot mutate dispatch records. Rotate database/Redis secrets with matching DB role passwords/ACL. Rotate API token hashes with a controlled overlap, then remove old hashes. Use admin-only readiness/metrics endpoints and monitor DB pools, outbox age/backlog, Redis pending/DLQ, worker restarts and 401/403/429/5xx. Back up PostgreSQL and test restores.


## Runtime role migration for existing PostgreSQL volumes

The init script runs only when PostgreSQL initializes a new volume. For an existing production volume, create the `rsa_outbox_runtime`, `rsa_event_worker_runtime`, `rsa_outbox`, and `rsa_event_worker` roles with independent passwords, grant only the privileges listed in `scripts/apply_runtime_db_grants.py`, set their search paths to `public`, and configure the four new *_DATABASE_URL_FILE secrets before changing Compose services. Validate effective privileges with `has_table_privilege` checks. After cutover and verification, revoke login and membership from the legacy shared `rsa_worker` identity; do not drop it until no old deployment or rollback uses it.
