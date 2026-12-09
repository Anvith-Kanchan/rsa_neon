#!/usr/bin/env python3
"""Ingest markdown operational SOPs/guidelines and backfill completed incidents into pgvector."""
from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.config import Settings
from app.database import Database
from app.infrastructure.embeddings.provider import build_embedding_provider
from app.infrastructure.llm.provider import build_llm_provider
from app.services.intelligence_service import IntelligenceService


def main() -> int:
    parser = argparse.ArgumentParser(description="Ingest operational knowledge & completed incidents into pgvector.")
    parser.add_argument("--kb-dir", default=str(REPO_ROOT / "knowledge_base"), help="Knowledge base markdown directory")
    parser.add_argument("--skip-incidents", action="store_true", help="Only ingest markdown files")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    settings = Settings.from_env()
    db = Database(settings.database_url)
    try:
        intelligence = IntelligenceService(
            db,
            embedding_provider=build_embedding_provider(settings),
            llm_provider=build_llm_provider(settings),
            rag_min_similarity=settings.rag_min_similarity,
        )
        kb_summary = intelligence.ingest_knowledge_directory(Path(args.kb_dir))
        incident_summary = None if args.skip_incidents else intelligence.backfill_completed_incidents()
        print(json.dumps({"knowledge_base": kb_summary, "incidents": incident_summary}, indent=2))
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
