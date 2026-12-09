# 10 — Scalability & Evolution Roadmap

## Scaling Path by Bottleneck
1. **API Layer:** Stateless WSGI processes behind a load balancer; scale horizontally with Gunicorn workers/threads or migrate HTTP routing to FastAPI/uvicorn while keeping the repository, service, and worker modules unchanged.
2. **PostgreSQL Write & Read Throughput:**
   - Add PgBouncer transaction pooling when API + worker replica counts exceed ~20.
   - Route read-heavy dispatcher dashboards and hybrid vector searches to a PostgreSQL read replica.
   - Partition `event_outbox` and `request_status_history` monthly by `created_at` / `changed_at` once row counts exceed tens of millions.
3. **pgvector Retrieval Scaling:**
   - Enable `HNSW` cosine index (`vector_cosine_ops`) once `knowledge_chunks` exceeds 10k rows.
   - Add PostgreSQL `tsvector` full-text search + Reciprocal Rank Fusion (RRF) alongside pgvector cosine similarity for exact error-code / pincode lexical recall.
4. **Worker Scaling:**
   - Run multiple `outbox-publisher` replicas safely thanks to `FOR UPDATE SKIP LOCKED`.
   - Run multiple `event-worker` replicas in the same Redis Consumer Group (`rsa-intelligence-workers`) with distinct `REDIS_CONSUMER_NAME` values for horizontal stream parallelism.
5. **Broker Evolution:**
   - Because `OutboxPublisherWorker` and `EventConsumerWorker` isolate transport behind `RedisRuntime`, migrating from Redis Streams to Kafka or Google Pub/Sub requires replacing only the transport adapter without touching transactional domain code.
