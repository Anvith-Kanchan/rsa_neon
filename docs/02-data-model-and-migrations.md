# 02 — Data Model & Migrations

## Authoritative Relational Tables
| Table | Primary Key | Purpose |
|---|---|---|
| `policies` | `policy_id` | Policy status (`ACTIVE`/`EXPIRED`/`CANCELLED`) and boolean `has_rsa_coverage`. |
| `service_partners` | `partner_id` | Partner status (`ACTIVE`/`INACTIVE`) and integer `capacity >= 1`. |
| `partner_pincodes` | `(partner_id, pincode)` | Normalized 6-digit pincode coverage index. |
| `partner_services` | `(partner_id, service_type)` | Normalized capability mapping (`Battery`, `Tyre`, `Towing`, `Lockout`). |
| `assistance_requests` | `request_id` | Core roadside dispatch ticket with `version` counter and `TIMESTAMPTZ` timestamps. |
| `request_status_history` | `id (BIGSERIAL)` | Append-only audit log of every lifecycle transition. |
| `idempotency_keys` | `idempotency_key` | SHA-256 request payload hash bound to the created `request_id`. |
| `event_outbox` | `event_id (UUID)` | Durable transactional outbox with partial index on `published_at IS NULL`. |
| `processed_events` | `(event_id, consumer_name)` | Idempotent consumer deduplication table. |
| `knowledge_chunks` | `id (UUID)` | `pgvector` embeddings (`vector(384)` default), `JSONB` metadata, `content_hash`, `source_version`. |

## Schema Management with Alembic
- Migrations live under `alembic/versions/` and run via `alembic upgrade head`.
- `CREATE EXTENSION IF NOT EXISTS vector;` runs inside the initial revision (`20261209_0001`).
- Never auto-mutate production schemas inside HTTP request handlers; Docker Compose runs a dedicated `migrate` one-shot container before starting `api`, `outbox-publisher`, and `event-worker`.

## SQLite to PostgreSQL Migration Workflow
`scripts/migrate_sqlite_to_postgres.py` supports `--dry-run` (default) and `--apply`:
1. Reads all 7 relational tables from a legacy SQLite database.
2. Validates foreign-key referential integrity before touching PostgreSQL.
3. Converts SQLite integer booleans (`0`/`1`) to native PostgreSQL `BOOLEAN` and ISO strings to `TIMESTAMPTZ`.
4. Inserts rows in topological parent-first order with `ON CONFLICT DO NOTHING` for safe re-runs.
5. Resets the `request_status_history` BIGSERIAL sequence via `setval(...)` and outputs a table-by-table verification report.
