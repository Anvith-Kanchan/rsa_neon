# Similar Incident Explorer

The incident explorer uses the existing PostgreSQL `knowledge_chunks` table and pgvector cosine-distance index. It does not introduce a second vector database.

## Retrieval

`POST /api/v1/intelligence/search` accepts a natural-language query and structured filters. The service embeds the query with the configured embedding provider, restricts retrieval to the same embedding model, applies PostgreSQL filters, and returns ranked chunks with similarity information and source identifiers.

Completed incidents are indexed from authoritative request and status-history records after the completion event is consumed. The redaction layer constructs the incident document before chunking and embedding. Repeated source versions are upserted idempotently.

Similarity is a ranking signal, not a probability or a mechanical diagnosis. Source request records remain authoritative. An indexing/provider failure must not change the core request lifecycle.

## Incident detail and comparison

- `GET /api/v1/intelligence/incidents/{incident_id}` returns a redacted summary and status-only lifecycle timestamps. It deliberately omits customer contact data, free-text audit notes and actor identifiers.
- `POST /api/v1/intelligence/compare` accepts two to four incident IDs. It compares exact structured attributes and shared terms in redacted symptom context. It does not use an LLM and does not infer a mechanical cause.
