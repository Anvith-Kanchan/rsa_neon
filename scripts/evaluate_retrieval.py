#!/usr/bin/env python3
"""Retrieval relevance evaluation benchmark (Precision@K, Recall@K, MRR, latency)."""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.config import Settings
from app.database import Database
from app.domain.models import IntelligenceSearchFilters, IntelligenceSearchInput
from app.infrastructure.embeddings.provider import build_embedding_provider
from app.infrastructure.llm.provider import build_llm_provider
from app.services.intelligence_service import IntelligenceService


def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate pgvector hybrid retrieval quality.")
    parser.add_argument("--dataset", default=str(REPO_ROOT / "tests" / "eval_dataset.json"))
    parser.add_argument("--k", type=int, default=3)
    args = parser.parse_args()

    dataset = json.loads(Path(args.dataset).read_text(encoding="utf-8"))
    settings = Settings.from_env()
    db = Database(settings.database_url)
    try:
        intelligence = IntelligenceService(
            db,
            embedding_provider=build_embedding_provider(settings),
            llm_provider=build_llm_provider(settings),
        )
        intelligence.ingest_knowledge_directory(REPO_ROOT / "knowledge_base")

        k = args.k
        precisions: list[float] = []
        recalls: list[float] = []
        rrs: list[float] = []
        latencies: list[float] = []

        for case in dataset:
            expected = set(case["expected_source_ids"])
            t0 = time.perf_counter()
            res = intelligence.search(
                IntelligenceSearchInput(
                    query=case["query"],
                    filters=IntelligenceSearchFilters(**(case.get("filters") or {})),
                    limit=k,
                )
            )
            latencies.append((time.perf_counter() - t0) * 1000.0)
            retrieved_ids = [r["source_id"] for r in res["results"]]
            hits = [1 if sid in expected else 0 for sid in retrieved_ids]
            precisions.append(sum(hits) / max(1, len(retrieved_ids)))
            recalls.append(len(set(retrieved_ids) & expected) / max(1, len(expected)))
            rr = 0.0
            for idx, sid in enumerate(retrieved_ids, start=1):
                if sid in expected:
                    rr = 1.0 / idx
                    break
            rrs.append(rr)

        report = {
            "cases": len(dataset),
            "k": k,
            "embedding_model": settings.embedding_model,
            "mean_precision_at_k": round(sum(precisions) / max(1, len(precisions)), 4),
            "mean_recall_at_k": round(sum(recalls) / max(1, len(recalls)), 4),
            "mrr": round(sum(rrs) / max(1, len(rrs)), 4),
            "avg_latency_ms": round(sum(latencies) / max(1, len(latencies)), 2),
        }
        print(json.dumps(report, indent=2))
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
