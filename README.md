# ACKO Roadside Assistance Neon — Production Architecture (PostgreSQL + pgvector + Redis)

**ACKO Roadside Assistance Neon** is a production-oriented roadside assistance dispatch, real-time event streaming, and AI operational intelligence platform.

## Core Architecture
- **Authoritative Relational Store (PostgreSQL 16):** Stores policies, partners, requests, status audit history, idempotency keys, transactional outbox (`event_outbox`), and consumer deduplication (`processed_events`) with strict constraints, row locks (`FOR UPDATE`), advisory locks (`pg_advisory_xact_lock`), and Alembic migrations.
- **Transactional Outbox + Redis Streams:** Every state mutation atomically commits domain state + an outbox event in PostgreSQL. A dedicated `outbox-publisher` relays events to Redis Streams (`rsa:events:v1`). Dedicated `event-worker` consumers process events via Redis Consumer Groups with `XAUTOCLAIM` crash recovery, PostgreSQL `processed_events` deduplication, and Dead-Letter Queue (`rsa:events:dlq`) routing.
- **Redis Ephemeral Layer (Non-Authoritative):** Powers short-TTL read caching, sliding-window rate limiting, Redis Streams transport, and Server-Sent Events (`/api/v1/events/stream`). If Redis is down, core transactional APIs remain 100% operational.
- **AI Operational Intelligence (PostgreSQL + pgvector):** Hybrid semantic search (`POST /api/v1/intelligence/search`) combining cosine similarity over `knowledge_chunks` with authoritative relational SQL filters, automatic PII redaction for completed incidents, and grounded RAG (`POST /api/v1/intelligence/ask`) with inline citations and extractive fallback when no external LLM key is configured.
- **Customer & Dispatcher Console:** Includes idempotent request intake, customer request history and cancellation, filtered dispatch queues, partner eligibility explanations, status transitions, audit history, and live capacity.
- **Demand Analytics:** Authenticated PostgreSQL-backed demand trends, pincode and issue breakdowns, partner current occupancy, demand-versus-coverage checks, and a documented 28-day moving-average forecast baseline with explicit insufficient-data handling.

## Quick Start (Docker Compose)

1. Copy the environment template and generate role-scoped API credentials:

   ```bash
   cp .env.example .env
   python scripts/generate_api_tokens.py
   ```

   Paste the generated JSON into the single-line `API_TOKENS_JSON` setting in `.env`. The generator prints high-entropy admin, dispatcher, and customer tokens. Keep `.env` private and never commit it.

2. Start the stack:

   ```bash
   docker compose up --build -d
   ```

3. Open `http://localhost:8000/` and paste the appropriate access token into the API access token field. Tokens are kept in the current browser session only.

For local development without authentication, set `AUTH_ENABLED=false` only on a local machine bound to `127.0.0.1`. Never disable authentication on a network-accessible deployment.
Once running:
1. Open the Operator & Customer Console at `http://localhost:8000/`.
2. Use the Customer Portal and Dispatcher Console for request intake and operations; the AI Ops Intelligence tab provides search and grounded assistance.
3. Sync operational SOPs into `pgvector`:
   ```bash
   curl -X POST http://localhost:8000/api/v1/intelligence/ingest \\
     -H "Authorization: Bearer $ADMIN_API_TOKEN"
   ```
3. Inspect health & operational metrics:
   ```bash
   curl http://localhost:8000/api/v1/health/ready \\
     -H "Authorization: Bearer $DISPATCHER_API_TOKEN"
   curl http://localhost:8000/api/v1/ops/metrics \\
     -H "Authorization: Bearer $ADMIN_API_TOKEN"
   ```

## Local Development Without Docker
```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
export DATABASE_URL=postgresql+psycopg://rsa_user:rsa_password@localhost:5432/rsa_neon
export REDIS_URL=redis://localhost:6379/0
python scripts/generate_api_tokens.py  # copy generated JSON into API_TOKENS_JSON in .env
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

## Production deployment and security

For the hardened Compose profile, separate PostgreSQL roles, Redis ACL, file-mounted secrets, network segmentation, and the OWASP-aligned security baseline, follow [Production Deployment](docs/PRODUCTION_DEPLOYMENT.md) and [Production Security Baseline](docs/PRODUCTION_SECURITY_BASELINE.md). Do not deploy the development Compose profile as-is to the public internet.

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

# Compare exact pgvector search with approximate HNSW search and report recall@k
python scripts/benchmark_pgvector.py --samples 30 --k 5 --ef-search 80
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
- `docs/11-authentication-and-release-hardening.md`
- `docs/PRODUCTION_SECURITY_BASELINE.md`
- `docs/PRODUCTION_DEPLOYMENT.md`
- `docs/LIVE_DISPATCH_CENTRE.md`
- `docs/INCIDENT_EXPLORER.md`
- `docs/OPERATIONS_ASSISTANT.md`
- `docs/DEMAND_ANALYTICS.md`
- `docs/REALTIME_EVENT_DELIVERY.md`
- `docs/TESTING_AND_DEMO.md`
- `docs/DECISIONS.md`
