# 01 — System Architecture

## Architectural Principles
1. **PostgreSQL is the Single Source of Truth:** All transactional domain state (policies, partners, requests, audit history, idempotency keys, outbox events, processed event markers, and vector knowledge chunks) lives durably in PostgreSQL 16.
2. **Redis is Strictly Ephemeral:** Redis provides event transport (Streams), low-TTL read caching, sliding-window rate limiting, and SSE fan-out. Every Redis key or stream entry can be lost without corrupting business state.
3. **Transactional Outbox Guarantee:** Domain mutations never dual-write to Redis directly. Instead, each transaction writes both domain rows and an `event_outbox` record atomically.
4. **Advisory AI Grounded in Authoritative Data:** Vector search and RAG assist dispatchers with SOPs and redacted historical resolutions, while never overriding relational rules for policy eligibility, partner capacity, or state transitions.

## Component Topology
```
Client / Dispatcher UI
        │ HTTP / SSE
        ▼
┌───────────────────────────────────────────┐
│  API Service (Werkzeug / Gunicorn WSGI)   │
│  • Domain Validation & State Machine      │
│  • Hybrid pgvector Search & Grounded RAG  │
│  • SSE Stream Proxy (/api/v1/events/...)  │
└──────┬───────────────────────────┬────────┘
       │ ACID Writes + Outbox      │ Cache / RateLimit / SSE Read
       ▼                           ▼
┌─────────────────────┐     ┌──────────────────────────────┐
│ PostgreSQL 16       │     │ Redis 7                      │
│ + pgvector          │     │ • Stream: rsa:events:v1      │
│ • assistance_reqs   │     │ • DLQ: rsa:events:dlq        │
│ • event_outbox      │     │ • Cache: rsa:cache:* (15s)   │
│ • knowledge_chunks  │     │ • RateLimit: rsa:ratelimit:* │
└──────┬──────────▲───┘     └───────▲──────────────────┬───┘
       │ Poll     │ Index & Dedup   │ XADD             │ XREADGROUP
       ▼          │                 │                  ▼
┌─────────────────┴──────┐    ┌─────┴──────────────────────┐
│ outbox-publisher       │───▶│ event-worker               │
│ FOR UPDATE SKIP LOCKED │    │ • Redacted Incident Embed  │
└────────────────────────┘    │ • Cache Invalidation / DLQ │
                              └────────────────────────────┘
```

## Concurrency Control Strategy
- **Idempotency Keys:** `pg_advisory_xact_lock(hashtextextended(:key, 0))` serializes concurrent duplicate POSTs with the same `Idempotency-Key`, returning `200 OK` on identical replay and `409 Conflict` on payload mismatch.
- **Partner Capacity Enforcement:** `assign_partner` locks the request (`FOR UPDATE`) and the service partner (`FOR UPDATE`) in a consistent order before counting active jobs (`ASSIGNED`, `EN_ROUTE`, `ARRIVED`), eliminating race-condition overbooking.
