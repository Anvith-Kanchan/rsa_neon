# 09 — Testing & Retrieval Evaluation

## Test Pyramid
1. **Pure Domain Unit Tests (`tests/test_domain_unit.py`):**
   - State machine transitions and terminal-state immutability
   - Pydantic payload normalization and validation rules
   - PII redaction guarantees for incident documents and outbox payloads
   - Markdown frontmatter parsing and deterministic chunking
   - Deterministic hash embedder normalization and semantic overlap properties
   - SQLite snapshot migration transformation and FK integrity validator
2. **PostgreSQL + pgvector + Redis Integration Tests (`tests/test_integration_postgres_redis.py`):**
   - Full lifecycle (`OPEN -> ASSIGNED -> EN_ROUTE -> ARRIVED -> COMPLETED`) and policy/partner rejections
   - Idempotency replay (`200`) and payload mismatch (`409`)
   - **Concurrency Stress Tests:** Multi-threaded partner capacity overbooking prevention (`capacity=1` with 6 racing threads -> exactly 1 succeeds) and concurrent duplicate `Idempotency-Key` creation
   - Transactional Outbox -> Redis Streams -> Event Consumer end-to-end delivery, duplicate delivery idempotency, DLQ routing on poison message, and Redis-down degraded resilience
   - Automatic redacted incident indexing on `REQUEST_COMPLETED`, hybrid pgvector search filtering, and grounded RAG citation & insufficient-evidence refusal
   - End-to-end SQLite-to-PostgreSQL migration verification

## Retrieval Relevance Evaluation
Run `python scripts/evaluate_retrieval.py --k 3` against `tests/eval_dataset.json` (10 curated roadside operational queries covering battery basements, tyre blowouts, AWD/EV flatbeds, lockouts, monsoon hydro-lock, and cancellation rules). Outputs `mean_precision_at_k`, `mean_recall_at_k`, `mrr`, and `avg_latency_ms`.


## Required CI checks

The GitHub Actions workflow starts the pgvector PostgreSQL image and Redis, applies all Alembic revisions, runs the full unittest suite against those services, ingests the bundled SOP corpus, and executes the HNSW benchmark smoke test. The PostgreSQL+Redis integration class skips when `TEST_DATABASE_URL` is absent, so CI explicitly sets it and must not treat a skipped integration suite as a passing database test.

The integration suite includes the original lifecycle, business-rule, idempotency, partner-capacity-one/two, concurrent duplicate request, same-request double-assignment, and assign/cancel race invariants, alongside Redis outage, outbox rollback, auth scope, and migration checks.
