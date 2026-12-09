# 03 — Event Pipeline & Transactional Outbox

## Why Transactional Outbox?
Publishing directly to Redis during an HTTP request creates dual-write anomalies: either PostgreSQL commits and Redis fails (lost event), or Redis publishes and PostgreSQL rolls back (phantom event). By inserting into `event_outbox` inside the same ACID transaction as the domain change, event emission is guaranteed whenever the business mutation commits.

## Outbox Publisher (`app/workers/outbox_publisher.py`)
1. Queries `event_outbox WHERE published_at IS NULL AND next_attempt_at <= NOW() ORDER BY created_at ASC LIMIT :batch FOR UPDATE SKIP LOCKED`.
2. Calls `XADD rsa:events:v1` with non-PII event metadata (`event_id`, `aggregate_type`, `aggregate_id`, `event_type`, `payload`, `created_at`).
3. On success, sets `published_at = NOW()` and records `stream_message_id`.
4. On failure (e.g., Redis temporarily unreachable), increments `attempts`, records `last_error`, and sets exponential backoff (`2^attempts` seconds capped at `OUTBOX_MAX_BACKOFF_SECONDS`).

## Event Consumer (`app/workers/event_consumer.py`)
1. Joins consumer group `rsa-intelligence-workers` on `rsa:events:v1`.
2. Reclaims stale unacknowledged messages from crashed workers via `XAUTOCLAIM` (`WORKER_AUTOCLAIM_IDLE_MS`).
3. Checks `processed_events` in PostgreSQL to guarantee idempotency across at-least-once deliveries.
4. On `REQUEST_COMPLETED`, builds a PII-redacted incident summary, embeds it, and upserts chunks into `knowledge_chunks`.
5. Invalidates relevant Redis caches, records `(event_id, consumer_name)` in `processed_events`, and calls `XACK`.
6. If a message fails repeatedly beyond `WORKER_MAX_RETRIES`, copies it with error metadata to `rsa:events:dlq` and `XACK`s it from the primary PEL.


## Publisher leases and transaction boundaries

The publisher claims due rows with `FOR UPDATE SKIP LOCKED`, assigns a short lease, and commits the claim transaction before any Redis network I/O. Publishing and marking success/failure occur outside the claim transaction, with each result recorded in a short PostgreSQL transaction guarded by the lease owner. A crashed publisher leaves an expiring lease for another worker to recover. A publish-success/DB-ack crash can still produce duplicate stream entries; consumers must remain idempotent using the stable outbox event ID.
