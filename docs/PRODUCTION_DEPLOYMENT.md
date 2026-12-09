# Production deployment

Requires Docker Compose v2.24+, a separate TLS reverse proxy/WAF and protected secret files outside the repository.

Create a protected folder such as `C:\\rsa-secrets`. Generate independent random passwords (at least 32 random bytes) for Postgres bootstrap, migrator, API, worker and Redis; URL-encode connection-string passwords.

Create secret files for the four passwords, migration/API/worker database URLs, Redis URL, Redis ACL and hash-only API token JSON. Use separate logins in each database URL. Generate the API token registry with `python scripts/generate_api_tokens.py`.

Example Redis ACL (use the same password as the Redis URL):
```text
user default off
user rsa_app on >REPLACE_WITH_RANDOM_REDIS_PASSWORD ~rsa:* &rsa:* +ping +get +setex +del +incr +zremrangebyscore +zadd +zcard +expire +multi +exec +discard +xgroup|create +xadd +xread +xreadgroup +xautoclaim +xack +xpending +xinfo|streams +xlen +client|setinfo
```

Copy `.env.production.example` to `.env.production`, update paths and protect it. Validate/start:
```powershell
docker compose --env-file .env.production -f docker-compose.yml -f docker-compose.production.yml config -q
docker compose --env-file .env.production -f docker-compose.yml -f docker-compose.production.yml up --build -d
docker compose --env-file .env.production -f docker-compose.yml -f docker-compose.production.yml ps
```

The Postgres bootstrap creates roles and enables pgvector only for a new data volume. For existing volumes, provision equivalent roles/grants manually before switching URLs. The overlay publishes no DB, Redis or API host ports. Join the TLS proxy to `rsa-production-edge` and proxy to `http://api:8000`. Provision TLS first.

API and event worker join egress for model/provider access; restrict this network through host/cloud firewall policy. DB, Redis, migration and outbox remain on the internal backend network. Rotate database/Redis secrets with matching DB role passwords/ACL. Rotate API token hashes with a controlled overlap, then remove old hashes. Use admin-only readiness/metrics endpoints and monitor DB pools, outbox age/backlog, Redis pending/DLQ, worker restarts and 401/403/429/5xx. Back up PostgreSQL and test restores.
