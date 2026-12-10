from __future__ import annotations

import logging
import re
import time
from pathlib import Path
from typing import Any

from app.database import Database
from app.domain.errors import NotFoundError
from app.domain.models import AssistantAskInput, IntelligenceSearchInput
from app.domain.redaction import build_redacted_incident_document
from app.infrastructure.embeddings.chunker import chunk_text, parse_markdown_frontmatter
from app.infrastructure.embeddings.provider import EmbeddingProvider
from app.infrastructure.llm.provider import LLMProvider
from app.repositories.assist_repository import AssistRepository
from app.repositories.knowledge_repository import KnowledgeRepository

logger = logging.getLogger("acko.intelligence_service")


class IntelligenceService:
    """Hybrid pgvector semantic search, redacted incident indexing, SOP ingestion, and grounded RAG."""

    def __init__(
        self,
        db: Database,
        *,
        embedding_provider: EmbeddingProvider,
        llm_provider: LLMProvider,
        assist_repo: AssistRepository | None = None,
        knowledge_repo: KnowledgeRepository | None = None,
        rag_min_similarity: float = 0.25,
    ) -> None:
        self.db = db
        self.embedding_provider = embedding_provider
        self.llm_provider = llm_provider
        self.assist_repo = assist_repo or AssistRepository()
        self.knowledge_repo = knowledge_repo or KnowledgeRepository()
        self.rag_min_similarity = rag_min_similarity

    def ingest_knowledge_directory(self, directory: Path) -> dict[str, Any]:
        if not directory.is_dir():
            raise FileNotFoundError(f"Knowledge base directory not found: {directory}")

        md_files = sorted(directory.glob("*.md"))
        summary = {"processed_files": 0, "inserted": 0, "updated": 0, "skipped_unchanged": 0, "documents": []}

        for md_path in md_files:
            raw = md_path.read_text(encoding="utf-8")
            fm, body = parse_markdown_frontmatter(raw)
            source_type = fm.get("source_type", "SOP").upper()
            if source_type not in {"SOP", "TROUBLESHOOTING", "GUIDELINE"}:
                source_type = "SOP"
            source_id = fm.get("source_id", md_path.stem.upper())
            title = fm.get("title", md_path.stem.replace("_", " ").title())
            issue_type = fm.get("issue_type", "ALL")

            chunks = chunk_text(
                title=title,
                text=body,
                metadata={
                    "issue_type": issue_type,
                    "filename": md_path.name,
                    "source_id": source_id,
                    "source_type": source_type,
                },
            )
            if not chunks:
                continue

            vectors = self.embedding_provider.embed_texts([f"{c.title}\n{c.content}" for c in chunks])
            payload_chunks = [
                {
                    "title": c.title,
                    "content": c.content,
                    "content_hash": c.content_hash,
                    "metadata": c.metadata,
                    "embedding": vec,
                }
                for c, vec in zip(chunks, vectors)
            ]

            with self.db.write_transaction() as conn:
                res = self.knowledge_repo.upsert_source_chunks(
                    conn,
                    source_type=source_type,
                    source_id=source_id,
                    chunks=payload_chunks,
                    embedding_model=self.embedding_provider.model_name,
                )

            summary["processed_files"] += 1
            summary[res["action"]] += 1
            summary["documents"].append(res)

        return summary

    def index_incident(self, request_id: str) -> dict[str, Any]:
        normalized = request_id.strip().upper()
        with self.db.read_connection() as conn:
            req = self.assist_repo.get_request(conn, normalized, include_history=True)
        if not req:
            raise NotFoundError(
                f"Cannot index incident: request '{normalized}' not found.",
                error_code="REQUEST_NOT_FOUND",
            )

        title, doc_text, metadata = build_redacted_incident_document(
            req, req.get("status_history") or []
        )
        chunks = chunk_text(title=title, text=doc_text, metadata=metadata)
        vectors = self.embedding_provider.embed_texts([f"{c.title}\n{c.content}" for c in chunks])
        payload_chunks = [
            {
                "title": c.title,
                "content": c.content,
                "content_hash": c.content_hash,
                "metadata": c.metadata,
                "embedding": vec,
            }
            for c, vec in zip(chunks, vectors)
        ]

        with self.db.write_transaction() as conn:
            result = self.knowledge_repo.upsert_source_chunks(
                conn,
                source_type="INCIDENT",
                source_id=normalized,
                chunks=payload_chunks,
                embedding_model=self.embedding_provider.model_name,
            )
        logger.info("incident_indexed request_id=%s action=%s", normalized, result["action"])
        return result

    def backfill_completed_incidents(self) -> dict[str, Any]:
        with self.db.read_connection() as conn:
            req_ids = self.assist_repo.list_completed_request_ids(conn)
        counts = {"total_completed": len(req_ids), "inserted": 0, "updated": 0, "skipped_unchanged": 0}
        for req_id in req_ids:
            res = self.index_incident(req_id)
            counts[res["action"]] += 1
        return counts

    def search(self, payload: IntelligenceSearchInput) -> dict[str, Any]:
        t0 = time.perf_counter()
        query_vec = self.embedding_provider.embed_query(payload.query)
        f = payload.filters
        with self.db.read_connection() as conn:
            matches = self.knowledge_repo.hybrid_search(
                conn,
                query_embedding=query_vec,
                embedding_model=self.embedding_provider.model_name,
                issue_type=f.issue_type.value if f.issue_type else None,
                pincode=f.pincode,
                status=f.status.value if f.status else None,
                source_type=f.source_type.value if f.source_type else None,
                date_from=f.date_from,
                date_to=f.date_to,
                limit=payload.limit,
                offset=payload.offset,
            )
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return {
            "query": payload.query,
            "filters": {
                "issue_type": f.issue_type.value if f.issue_type else None,
                "pincode": f.pincode,
                "status": f.status.value if f.status else None,
                "source_type": f.source_type.value if f.source_type else None,
                "date_from": f.date_from,
                "date_to": f.date_to,
            },
            "embedding_model": self.embedding_provider.model_name,
            "latency_ms": latency_ms,
            "count": len(matches),
            "results": matches,
        }

    def get_incident_detail(self, request_id: str) -> dict[str, Any]:
        normalized = request_id.strip().upper()
        with self.db.read_connection() as conn:
            req = self.assist_repo.get_request(conn, normalized, include_history=True)
        if not req:
            raise NotFoundError(
                f"Incident '{normalized}' was not found.",
                error_code="INCIDENT_NOT_FOUND",
            )
        title, document_text, metadata = build_redacted_incident_document(
            req, req.get("status_history") or []
        )
        history = [
            {
                "changed_at": item.get("changed_at"),
                "previous_status": item.get("previous_status"),
                "new_status": item.get("new_status"),
            }
            for item in (req.get("status_history") or [])
        ]
        resolution = next(
            (line.split(":", 1)[1].strip() for line in document_text.splitlines()
             if line.startswith("Resolution Summary:")),
            None,
        )
        if resolution == "Standard roadside service completed.":
            resolution = None
        symptoms = next(
            (line.split(":", 1)[1].strip() for line in document_text.splitlines()
             if line.startswith("Area & Symptom Context:")),
            None,
        )
        return {
            "incident": {
                "incident_id": normalized,
                "title": title,
                "issue_type": metadata["issue_type"],
                "pincode": metadata["pincode"],
                "status": metadata["status"],
                "created_at": metadata["created_at"],
                "updated_at": metadata["updated_at"],
                "redacted_summary": document_text,
                "symptom_context": symptoms,
                "resolution_summary": resolution,
                "history": history,
                "redacted": True,
            }
        }

    def get_source_detail(self, source_type: str, source_id: str) -> dict[str, Any]:
        normalized_type = source_type.strip().upper()
        normalized_id = source_id.strip()
        if normalized_type == "INCIDENT":
            return self.get_incident_detail(normalized_id)
        if normalized_type not in {"SOP", "TROUBLESHOOTING", "GUIDELINE"}:
            raise ValueError("Unsupported knowledge source type.")
        with self.db.read_connection() as conn:
            chunks = self.knowledge_repo.get_source_chunks(
                conn, source_type=normalized_type, source_id=normalized_id
            )
        if not chunks:
            raise NotFoundError(
                f"Knowledge source '{normalized_id}' was not found.",
                error_code="SOURCE_NOT_FOUND",
            )
        return {
            "source": {
                "source_type": normalized_type,
                "source_id": normalized_id,
                "title": chunks[0]["title"],
                "source_version": max(item["source_version"] for item in chunks),
                "chunks": chunks,
            }
        }

    def compare_incidents(self, request_ids: list[str]) -> dict[str, Any]:
        normalized_ids = list(dict.fromkeys(item.strip().upper() for item in request_ids))
        if not 2 <= len(normalized_ids) <= 4:
            raise ValueError("Select between two and four distinct incident IDs.")
        incidents = [self.get_incident_detail(item)["incident"] for item in normalized_ids]
        fields = ("issue_type", "pincode", "status")
        common = {
            field: incidents[0][field]
            for field in fields
            if all(item[field] == incidents[0][field] for item in incidents)
        }
        differences = {
            field: {item["incident_id"]: item[field] for item in incidents}
            for field in fields
            if len({item[field] for item in incidents}) > 1
        }
        token_sets = [
            set(re.findall(r"[a-z0-9]{4,}", (item.get("symptom_context") or "").lower()))
            - {"with", "from", "that", "this", "near", "vehicle", "customer", "issue"}
            for item in incidents
        ]
        shared_terms = sorted(set.intersection(*token_sets)) if token_sets else []
        return {
            "count": len(incidents),
            "common_attributes": common,
            "differences": differences,
            "shared_symptom_terms": shared_terms,
            "comparison_basis": "Exact structured-field equality and shared redacted symptom terms; no LLM interpretation or inferred mechanical cause.",
            "incidents": incidents,
        }

    def ask_assistant(self, payload: AssistantAskInput) -> dict[str, Any]:
        t0 = time.perf_counter()
        augmented_query = payload.question
        request_context = None
        effective_issue_type = payload.filters.issue_type.value if payload.filters.issue_type else None

        if payload.request_id:
            normalized = payload.request_id.strip().upper()
            with self.db.read_connection() as conn:
                req = self.assist_repo.get_request(conn, normalized, include_history=False)
            if req:
                request_context = {
                    "request_id": req["request_id"],
                    "issue_type": req["issue_type"],
                    "pincode": req["pincode"],
                    "status": req["status"],
                    "assigned_partner_id": req["assigned_partner_id"],
                }
                augmented_query = (
                    f"{payload.question} | Active ticket context: issue={req['issue_type']} "
                    f"pincode={req['pincode']} status={req['status']}"
                )
                if not effective_issue_type:
                    effective_issue_type = req["issue_type"]

        query_vec = self.embedding_provider.embed_query(augmented_query)
        with self.db.read_connection() as conn:
            matches = self.knowledge_repo.hybrid_search(
                conn,
                query_embedding=query_vec,
                embedding_model=self.embedding_provider.model_name,
                issue_type=effective_issue_type,
                pincode=payload.filters.pincode,
                status=payload.filters.status.value if payload.filters.status else None,
                source_type=payload.filters.source_type.value if payload.filters.source_type else None,
                limit=payload.limit,
                offset=0,
            )

        grounded_matches = [m for m in matches if float(m["similarity"]) >= self.rag_min_similarity]
        insufficient_evidence = len(grounded_matches) == 0

        if insufficient_evidence:
            answer = (
                "Insufficient evidence in the indexed operational SOPs and redacted incident history "
                "to answer this question reliably. Verify with a senior dispatch supervisor or ingest "
                "relevant operational documentation."
            )
            mode = "insufficient_evidence"
        else:
            try:
                answer = self.llm_provider.generate_grounded_answer(
                    question=payload.question,
                    context_blocks=grounded_matches,
                )
                mode = "llm_rag" if self.llm_provider.is_enabled() else "extractive_grounded"
            except Exception as exc:
                logger.warning(
                    "LLM generation failed (error_type=%s); falling back to extractive mode.",
                    type(exc).__name__,
                )
                from app.infrastructure.llm.provider import NullLLMProvider
                answer = NullLLMProvider().generate_grounded_answer(
                    question=payload.question,
                    context_blocks=grounded_matches,
                )
                mode = "extractive_fallback_after_llm_error"

        citations = [
            {
                "citation_tag": f"[{m['source_type']}:{m['source_id']}#{m['chunk_index']}]",
                "source_type": m["source_type"],
                "source_id": m["source_id"],
                "chunk_index": m["chunk_index"],
                "title": m["title"],
                "similarity": m["similarity"],
                "excerpt": m["excerpt"],
                "authoritative_record": m["authoritative_record"],
            }
            for m in grounded_matches
        ]

        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return {
            "question": payload.question,
            "mode": mode,
            "llm_provider": self.llm_provider.provider_name,
            "llm_model": self.llm_provider.model_name,
            "insufficient_evidence": insufficient_evidence,
            "request_context": request_context,
            "answer": answer,
            "citations": citations,
            "latency_ms": latency_ms,
        }

    def get_index_stats(self) -> dict[str, Any]:
        with self.db.read_connection() as conn:
            return self.knowledge_repo.get_index_stats(conn)
