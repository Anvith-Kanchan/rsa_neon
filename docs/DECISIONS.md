# Architectural Decisions & Trade-Offs

| # | Decision | Rationale | Alternative Considered & Rejected |
| :--- | :--- | :--- | :--- |
| 1 | **PostgreSQL is authoritative; Redis is non-authoritative** | Request state, audit history, idempotency, and outbox records commit atomically in PostgreSQL. Redis supports cache, rate limits, SSE transport, and workers without becoming a source of truth. | Making request availability depend on Redis or dual-writing domain data. |
| 2 | **Partner capacity is derived from active request statuses** | Capacity cannot drift from a separately maintained counter; completion and cancellation release slots through the request transition itself. Assignment serializes on PostgreSQL row locks. | A mutable `available_capacity` field or Redis-only capacity reservation. |
| 3 | **Domain events use a transactional outbox** | A state change and its event record commit together, while a retryable publisher delivers events to Redis Streams. Consumers deduplicate in PostgreSQL. | Publishing directly to Redis inside the request transaction, which cannot make the two systems atomic. |
| 4 | **Idempotency keys are recorded only for accepted requests** | Rejected policies do not poison a client key. Matching replays return the original request; reusing a key with a different normalized payload conflicts. | Persisting rejected responses as successful idempotency records. |
| 5 | **Assignment is a separate endpoint from status transitions** | `OPEN → ASSIGNED` always includes partner eligibility and capacity validation; generic status updates cannot bypass those checks. | Allowing `PATCH /status` to accept an optional partner ID. |
| 6 | **Vanilla JavaScript and CSS are served by the application** | The customer, dispatcher, and intelligence workflows need no separate frontend build or runtime. | A second application deployment and asset-build pipeline for a small console. |
| 7 | **Retrieval combines pgvector with relational filters and redaction** | Semantic ranking remains constrained by structured source metadata, while completed incident text is redacted before indexing. | Unfiltered vector-only retrieval over raw operational records. |
