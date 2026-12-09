# ACKO Roadside Assistance Neon — Production Architecture (PostgreSQL + pgvector + Redis)

**ACKO Roadside Assistance Neon** is a production-grade roadside assistance dispatch, real-time event streaming, and AI operational intelligence platform.

## Core Architecture
- **Authoritative Relational Store (PostgreSQL 16):** Stores policies, partners, requests, status audit history, idempotency keys, transactional outbox (`event_outbox`), and consumer deduplication (`processed_events`) with strict constraints, row locks (`FOR UPDATE`), advisory locks (`pg_advisory_xact_lock`), and Alembic migrations.
- **Transactional Outbox + Redis Streams:** Every state mutation atomically commits domain state + an outbox event in PostgreSQL. A dedicated `outbox-publisher` relays events to Redis Streams (`rsa:events:v1`). Dedicated `event-worker` consumers process events via Redis Consumer Groups with `XAUTOCLAIM` crash recovery, PostgreSQL `processed_events` deduplication, and Dead-Letter Queue (`rsa:events:dlq`) routing.
- **Redis Ephemeral Layer (Non-Authoritative):** Powers short-TTL read caching, sliding-window rate limiting, Redis Streams transport, and Server-Sent Events (`/api/v1/events/stream`). If Redis is down, core transactional APIs remain 100% operational.
- **AI Operational Intelligence (PostgreSQL + pgvector):** Hybrid semantic search (`POST /api/v1/intelligence/search`) combining cosine similarity over `knowledge_chunks` with authoritative relational SQL filters, automatic PII redaction for completed incidents, and grounded RAG (`POST /api/v1/intelligence/ask`) with inline citations and extractive fallback when no external LLM key is configured.
- **Customer & Dispatcher Console:** Includes idempotent request intake, customer request history and cancellation, filtered dispatch queues, partner eligibility explanations, status transitions, audit history, and live capacity.

## Quick Start (Docker Compose)
```bash
cp .env.example .env
docker compose up --build
```
Once running:
1. Open the Operator & Customer Console at `http://localhost:8000/`.
2. Use the Customer Portal and Dispatcher Console for request intake and operations; the AI Ops Intelligence tab provides search and grounded assistance.
3. Sync operational SOPs into `pgvector`:
   ```bash
   curl -X POST http://localhost:8000/api/v1/intelligence/ingest
   ```
3. Inspect health & operational metrics:
   ```bash
   curl http://localhost:8000/api/v1/health/ready
   curl http://localhost:8000/api/v1/ops/metrics
   ```

## Local Development Without Docker
```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
export DATABASE_URL=postgresql+psycopg://rsa_user:rsa_password@localhost:5432/rsa_neon
export REDIS_URL=redis://localhost:6379/0
alembic upgrade head
python -m app.seed
python scripts/ingest_knowledge.py

# Terminal 1: API
python run.py
# Terminal 2: Outbox Publisher
python -m app.workers.outbox_publisher
# Terminal 3: Event Consumer & Incident Indexer
python -m app.workers.event_consumer
```

## SQLite to PostgreSQL Migration
```bash
# Dry-run validation
python scripts/migrate_sqlite_to_postgres.py --sqlite-path /path/to/legacy.db --dry-run

# Apply idempotent import
python scripts/migrate_sqlite_to_postgres.py --sqlite-path /path/to/legacy.db --apply
```

## Running Tests & Retrieval Benchmark
```bash
# Pure unit tests (no DB/Redis required)
python -m unittest tests.test_domain_unit

# Full PostgreSQL + pgvector + Redis integration & concurrency tests
export TEST_DATABASE_URL=postgresql+psycopg://rsa_user:rsa_password@localhost:5432/rsa_neon_test
export TEST_REDIS_URL=redis://localhost:6379/1
python -m unittest discover -s tests -p "test_*.py"

# Retrieval quality benchmark (Precision@3, Recall@3, MRR)
python scripts/evaluate_retrieval.py --k 3
```

## Documentation Index
See `docs/` for complete architectural, operational, security, and scalability documentation:
- `docs/01-system-architecture.md`
- `docs/02-data-model-and-migrations.md`
- `docs/03-event-pipeline-and-outbox.md`
- `docs/04-redis-architecture-and-resilience.md`
- `docs/05-pgvector-and-rag-intelligence.md`
- `docs/06-api-contract.md`
- `docs/07-privacy-security-and-pii-redaction.md`
- `docs/08-operations-runbook.md`
- `docs/09-testing-and-evaluation.md`
- `docs/10-scalability-and-evolution.md`
- `docs/DECISIONS.md`
