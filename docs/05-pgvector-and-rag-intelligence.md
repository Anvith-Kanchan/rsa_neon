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


## Embedding model identity and HNSW

The vector schema is fixed to 384 dimensions in the initial immutable migration. The stored `embedding_model` value includes the provider/model/revision identity and retrieval filters to that identity. A model or revision change requires re-ingestion/re-embedding before the new vector space is queried.

Migration `20261209_0002` creates an HNSW index using `vector_cosine_ops` (`m=16`, `ef_construction=64`). Run `python scripts/benchmark_pgvector.py --samples 30 --k 5 --ef-search 80` on representative data to compare exact search latency, HNSW latency, and mean recall@k. Small datasets may be faster with exact scans; do not claim an HNSW speedup from tiny demo data.


## Pinned default embedding model

The default local model is `sentence-transformers/all-MiniLM-L6-v2`, pinned to Hugging Face repository revision `1110a243fdf4706b3f48f1d95db1a4f5529b4d41`. The model card describes this model as a 384-dimensional sentence embedding model. See [the model repository](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2). The revision is included in the stored embedding identity; change it only with a controlled full re-embedding operation.
