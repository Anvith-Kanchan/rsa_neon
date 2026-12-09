#!/usr/bin/env python3
"""Compare exact pgvector search with the HNSW approximate-neighbour index."""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from sqlalchemy import text

from app.config import Settings
from app.database import Database
from app.infrastructure.embeddings.provider import build_embedding_provider
from app.repositories.knowledge_repository import format_vector_literal


def _search(conn: Any, vector: list[float], model: str, k: int) -> tuple[list[str], float, str]:
    query = text(
        """
        SELECT id::text AS id
        FROM knowledge_chunks
        WHERE embedding_model = :model
        ORDER BY embedding <=> CAST(:query_vector AS vector)
        LIMIT :k
        """
    )
    started = time.perf_counter()
    rows = conn.execute(
        query,
        {"model": model, "query_vector": format_vector_literal(vector), "k": k},
    ).mappings().all()
    return [str(row["id"]) for row in rows], (time.perf_counter() - started) * 1000.0, ""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=30)
    parser.add_argument("--k", type=int, default=5)
    parser.add_argument("--ef-search", type=int, default=80)
    args = parser.parse_args()
    if args.samples < 1 or args.k < 1 or args.ef_search < args.k:
        parser.error("samples/k must be positive and ef-search must be >= k")

    settings = Settings.from_env()
    db = Database(
        settings.database_url,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_timeout=settings.db_pool_timeout,
    )
    provider = build_embedding_provider(settings)
    model_name = provider.model_name
    try:
        with db.read_connection() as conn:
            vector_rows = conn.execute(
                text(
                    """
                    SELECT embedding::text AS vector
                    FROM knowledge_chunks
                    WHERE embedding_model = :model
                    ORDER BY created_at ASC
                    LIMIT :samples
                    """
                ),
                {"model": model_name, "samples": args.samples},
            ).mappings().all()
        if not vector_rows:
            raise SystemExit(
                f"No vectors found for embedding model {model_name!r}. Run scripts/ingest_knowledge.py first."
            )

        exact_ms: list[float] = []
        hnsw_ms: list[float] = []
        recalls: list[float] = []
        hnsw_plan_used = False
        for row in vector_rows:
            raw = str(row["vector"]).strip("[]")
            query_vector = [float(value) for value in raw.split(",") if value.strip()]
            if len(query_vector) != settings.embedding_dimensions:
                raise RuntimeError(
                    f"Stored vector dimension {len(query_vector)} does not match configured dimension "
                    f"{settings.embedding_dimensions}."
                )

            with db.write_transaction() as conn:
                conn.execute(text("SET LOCAL enable_indexscan = off"))
                conn.execute(text("SET LOCAL enable_bitmapscan = off"))
                conn.execute(text("SET LOCAL enable_seqscan = on"))
                exact_ids, exact_time, _ = _search(conn, query_vector, model_name, args.k)

            with db.write_transaction() as conn:
                conn.execute(text("SET LOCAL enable_seqscan = off"))
                conn.execute(text("SET LOCAL enable_bitmapscan = off"))
                conn.execute(text("SET LOCAL enable_indexscan = on"))
                conn.execute(text(f"SET LOCAL hnsw.ef_search = {int(args.ef_search)}"))
                plan = conn.execute(
                    text(
                        """
                        EXPLAIN
                        SELECT id
                        FROM knowledge_chunks
                        WHERE embedding_model = :model
                        ORDER BY embedding <=> CAST(:query_vector AS vector)
                        LIMIT :k
                        """
                    ),
                    {"model": model_name, "query_vector": format_vector_literal(query_vector), "k": args.k},
                ).scalars().all()
                hnsw_plan_used = hnsw_plan_used or any("hnsw" in str(line).lower() for line in plan)
                hnsw_ids, hnsw_time, _ = _search(conn, query_vector, model_name, args.k)

            exact_ms.append(exact_time)
            hnsw_ms.append(hnsw_time)
            recalls.append(len(set(exact_ids) & set(hnsw_ids)) / max(1, len(set(exact_ids))))

        report = {
            "embedding_model": model_name,
            "samples": len(vector_rows),
            "k": args.k,
            "ef_search": args.ef_search,
            "exact_average_ms": round(sum(exact_ms) / len(exact_ms), 3),
            "hnsw_average_ms": round(sum(hnsw_ms) / len(hnsw_ms), 3),
            "mean_recall_at_k": round(sum(recalls) / len(recalls), 4),
            "hnsw_index_used_in_explain": hnsw_plan_used,
            "note": "Small corpora may be faster with exact search; benchmark on representative production-sized data before tuning.",
        }
        print(json.dumps(report, indent=2))
        return 0 if hnsw_plan_used else 2
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
