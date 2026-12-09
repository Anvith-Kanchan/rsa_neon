# 08 — Operations Runbook

## Routine Checks
- **Readiness:** `curl -s http://localhost:8000/api/v1/health/ready | jq`
- **Pipeline Metrics:** `curl -s http://localhost:8000/api/v1/ops/metrics | jq`
  - Alert if `outbox.backlog_count > 100` or `outbox.oldest_unpublished_age_seconds > 60`.
  - Alert if `redis_streams.dlq_length > 0`.
  - Alert if `knowledge_index.unindexed_completed_incidents > 20`.

## Incident Playbooks
### 1. Redis Outage
- **Impact:** Core dispatch APIs remain online. SSE degrades gracefully; outbox rows accumulate safely in PostgreSQL.
- **Recovery:** Restore Redis (`docker compose restart redis`). `outbox-publisher` automatically drains unpublished rows on its next poll cycle without manual intervention.

### 2. Dead-Letter Queue (`rsa:events:dlq`) Non-Empty
- Inspect entries: `redis-cli XRANGE rsa:events:dlq - + COUNT 20`
- Fix the root cause (e.g., corrupted embedding model config or downstream outage).
- For missed completed incidents, run `python scripts/ingest_knowledge.py` to idempotently backfill all completed incidents from PostgreSQL.

### 3. Re-Embedding After Model Upgrade
- Update `EMBEDDING_MODEL` (and `EMBEDDING_DIMENSIONS` via a new Alembic migration if dimensions change).
- Run `python scripts/ingest_knowledge.py`. Because `upsert_source_chunks()` compares both `content_hash` and `embedding_model`, all documents and completed incidents re-embed cleanly and increment `source_version`.
