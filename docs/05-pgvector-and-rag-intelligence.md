# 05 — pgvector & Grounded RAG Operational Intelligence

## Hybrid Retrieval Pipeline
`POST /api/v1/intelligence/search` executes a single PostgreSQL query that joins `knowledge_chunks` with authoritative `assistance_requests`:
- **Semantic Ranking:** Cosine distance via `pgvector` operator `kc.embedding <=> CAST(:qvec AS vector)`.
- **Relational Filtering:** Exact filters for `issue_type`, `pincode`, `status`, `source_type`, `date_from`, and `date_to` evaluated against authoritative relational columns (`ar.*`) for incidents and JSONB metadata for SOPs.
- **Honest Similarity Framing:** Every result explicitly notes that similarity (0–1) reflects topical relevance rather than diagnostic certainty.

## Embedding & LLM Provider Abstraction
- **Default Embeddings (`EMBEDDING_PROVIDER=local`):** `sentence-transformers/all-MiniLM-L6-v2` (384 dimensions) with automatic fallback to `DeterministicHashEmbeddingProvider` if model weights cannot be downloaded in offline environments. Also supports `hash` (fast CI/unit testing) and `openai` (OpenAI-compatible `/v1/embeddings`).
- **Grounded RAG (`POST /api/v1/intelligence/ask`):**
  - Enforces a minimum similarity gate (`RAG_MIN_SIMILARITY`, default `0.25`). Below threshold, responds with explicit `insufficient_evidence: true` instead of guessing.
  - When `LLM_PROVIDER=openai` and `LLM_API_KEY` is present, prompts the LLM with strict citation rules (`[SOURCE_TYPE:SOURCE_ID#CHUNK_INDEX]`).
  - When `LLM_PROVIDER=none` (default), synthesizes an extractive grounded response with full citations so the platform remains useful with zero paid API keys.

## Vector Index Scaling Note
Small-to-medium operational corpora (<20k chunks) achieve exact recall with sequential `pgvector` cosine scan in single-digit milliseconds. Once `knowledge_chunks` grows beyond ~10,000 rows, add an HNSW index via an Alembic migration:
```sql
CREATE INDEX CONCURRENTLY idx_knowledge_chunks_embedding_hnsw
ON knowledge_chunks USING hnsw (embedding vector_cosine_ops)
WITH (m = 16, ef_construction = 64);
```
