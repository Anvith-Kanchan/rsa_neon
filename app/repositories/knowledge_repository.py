from __future__ import annotations

import json
import uuid
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection

from app.infrastructure.postgres.connection import to_iso_z


def format_vector_literal(embedding: list[float]) -> str:
    return "[" + ",".join(f"{float(v):.8f}" for v in embedding) + "]"


class KnowledgeRepository:
    """PostgreSQL + pgvector repository for operational documents and redacted incidents."""

    def get_existing_source_state(
        self, conn: Connection, *, source_type: str, source_id: str
    ) -> dict[int, dict[str, Any]]:
        rows = conn.execute(
            text(
                """
                SELECT chunk_index, content_hash, source_version, embedding_model
                FROM knowledge_chunks
                WHERE source_type = :source_type AND source_id = :source_id
                ORDER BY chunk_index ASC
                """
            ),
            {"source_type": source_type, "source_id": source_id},
        ).mappings().all()
        return {int(r["chunk_index"]): dict(r) for r in rows}

    def upsert_source_chunks(
        self,
        conn: Connection,
        *,
        source_type: str,
        source_id: str,
        chunks: list[dict[str, Any]],
        embedding_model: str,
    ) -> dict[str, Any]:
        existing = self.get_existing_source_state(conn, source_type=source_type, source_id=source_id)
        existing_max_version = max((int(v["source_version"]) for v in existing.values()), default=0)

        same_count = len(existing) == len(chunks)
        unchanged = same_count and all(
            idx in existing
            and existing[idx]["content_hash"] == chunk["content_hash"]
            and existing[idx]["embedding_model"] == embedding_model
            for idx, chunk in enumerate(chunks)
        )
        if unchanged:
            return {
                "source_type": source_type,
                "source_id": source_id,
                "action": "skipped_unchanged",
                "chunk_count": len(chunks),
                "source_version": existing_max_version,
            }

        next_version = existing_max_version + 1
        for idx, chunk in enumerate(chunks):
            vec_literal = format_vector_literal(chunk["embedding"])
            conn.execute(
                text(
                    """
                    INSERT INTO knowledge_chunks (
                        id, source_type, source_id, chunk_index, title, content,
                        metadata, content_hash, embedding, embedding_model,
                        source_version, created_at, updated_at
                    ) VALUES (
                        :id, :source_type, :source_id, :chunk_index, :title, :content,
                        CAST(:metadata AS jsonb), :content_hash, CAST(:embedding AS vector),
                        :embedding_model, :source_version, NOW(), NOW()
                    )
                    ON CONFLICT (source_type, source_id, chunk_index)
                    DO UPDATE SET
                        title = EXCLUDED.title,
                        content = EXCLUDED.content,
                        metadata = EXCLUDED.metadata,
                        content_hash = EXCLUDED.content_hash,
                        embedding = EXCLUDED.embedding,
                        embedding_model = EXCLUDED.embedding_model,
                        source_version = EXCLUDED.source_version,
                        updated_at = NOW()
                    """
                ),
                {
                    "id": str(uuid.uuid4()),
                    "source_type": source_type,
                    "source_id": source_id,
                    "chunk_index": idx,
                    "title": chunk["title"],
                    "content": chunk["content"],
                    "metadata": json.dumps(chunk.get("metadata") or {}, ensure_ascii=False),
                    "content_hash": chunk["content_hash"],
                    "embedding": vec_literal,
                    "embedding_model": embedding_model,
                    "source_version": next_version,
                },
            )

        conn.execute(
            text(
                """
                DELETE FROM knowledge_chunks
                WHERE source_type = :source_type
                  AND source_id = :source_id
                  AND chunk_index >= :chunk_count
                """
            ),
            {"source_type": source_type, "source_id": source_id, "chunk_count": len(chunks)},
        )

        return {
            "source_type": source_type,
            "source_id": source_id,
            "action": "updated" if existing else "inserted",
            "chunk_count": len(chunks),
            "source_version": next_version,
        }

    def hybrid_search(
        self,
        conn: Connection,
        *,
        query_embedding: list[float],
        embedding_model: str,
        issue_type: str | None = None,
        pincode: str | None = None,
        status: str | None = None,
        source_type: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        limit: int = 5,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        vec_literal = format_vector_literal(query_embedding)
        params: dict[str, Any] = {
            "qvec": vec_literal,
            "embedding_model": embedding_model,
            "source_type": source_type or None,
            "issue_type": issue_type or None,
            "pincode": pincode or None,
            "status": status or None,
            "date_from": date_from or None,
            "date_to": date_to or None,
            "limit": limit,
            "offset": offset,
        }

        rows = conn.execute(
            text(
                """
                SELECT
                    kc.id::text AS chunk_id,
                    kc.source_type,
                    kc.source_id,
                    kc.chunk_index,
                    kc.title,
                    kc.content,
                    kc.metadata,
                    kc.embedding_model,
                    kc.source_version,
                    kc.updated_at,
                    ar.issue_type AS auth_issue_type,
                    ar.pincode AS auth_pincode,
                    ar.status AS auth_status,
                    ar.assigned_partner_id AS auth_partner_id,
                    ar.created_at AS auth_created_at,
                    ar.updated_at AS auth_updated_at,
                    1.0 - (kc.embedding <=> CAST(:qvec AS vector)) AS similarity
                FROM knowledge_chunks kc
                LEFT JOIN assistance_requests ar
                    ON kc.source_type = 'INCIDENT' AND ar.request_id = kc.source_id
                WHERE kc.embedding_model = :embedding_model
                  AND (CAST(:source_type AS text) IS NULL OR kc.source_type = :source_type)
                  AND (
                    CAST(:issue_type AS text) IS NULL
                    OR (
                      (kc.source_type = 'INCIDENT' AND ar.issue_type = :issue_type)
                      OR (kc.source_type <> 'INCIDENT' AND
                          (kc.metadata->>'issue_type' = :issue_type OR kc.metadata->>'issue_type' = 'ALL'))
                    )
                  )
                  AND (
                    CAST(:pincode AS varchar(6)) IS NULL
                    OR (kc.source_type = 'INCIDENT' AND ar.pincode = :pincode)
                  )
                  AND (
                    CAST(:status AS text) IS NULL
                    OR (kc.source_type = 'INCIDENT' AND ar.status = :status)
                  )
                  AND (
                    CAST(:date_from AS timestamptz) IS NULL
                    OR COALESCE(ar.updated_at, kc.updated_at) >= CAST(:date_from AS timestamptz)
                  )
                  AND (
                    CAST(:date_to AS timestamptz) IS NULL
                    OR COALESCE(ar.updated_at, kc.updated_at) <= CAST(:date_to AS timestamptz)
                  )
                ORDER BY kc.embedding <=> CAST(:qvec AS vector)
                LIMIT :limit OFFSET :offset
                """
            ),
            params,
        ).mappings().all()

        results: list[dict[str, Any]] = []
        for row in rows:
            sim = round(max(0.0, min(1.0, float(row["similarity"]))), 4)
            excerpt = str(row["content"])[:320].strip()
            if len(str(row["content"])) > 320:
                excerpt += "..."
            authoritative_record = None
            if row["source_type"] == "INCIDENT" and row["auth_status"] is not None:
                authoritative_record = {
                    "request_id": row["source_id"],
                    "issue_type": row["auth_issue_type"],
                    "pincode": row["auth_pincode"],
                    "status": row["auth_status"],
                    "assigned_partner_id": row["auth_partner_id"],
                    "created_at": to_iso_z(row["auth_created_at"]),
                    "updated_at": to_iso_z(row["auth_updated_at"]),
                }
            results.append(
                {
                    "chunk_id": row["chunk_id"],
                    "source_type": row["source_type"],
                    "source_id": row["source_id"],
                    "chunk_index": int(row["chunk_index"]),
                    "title": row["title"],
                    "similarity": sim,
                    "similarity_note": "Semantic similarity score (0-1); indicates topical relevance, not diagnostic certainty.",
                    "excerpt": excerpt,
                    "content": row["content"],
                    "metadata": row["metadata"] or {},
                    "authoritative_record": authoritative_record,
                    "embedding_model": row["embedding_model"],
                    "source_version": int(row["source_version"]),
                    "updated_at": to_iso_z(row["updated_at"]),
                }
            )
        return results

    def get_source_chunks(
        self, conn: Connection, *, source_type: str, source_id: str
    ) -> list[dict[str, Any]]:
        rows = conn.execute(
            text(
                """
                SELECT source_type, source_id, chunk_index, title, content, metadata,
                       source_version, embedding_model, updated_at
                FROM knowledge_chunks
                WHERE source_type = :source_type AND source_id = :source_id
                ORDER BY chunk_index ASC
                """
            ),
            {"source_type": source_type, "source_id": source_id},
        ).mappings().all()
        return [
            {
                "source_type": row["source_type"],
                "source_id": row["source_id"],
                "chunk_index": int(row["chunk_index"]),
                "title": row["title"],
                "content": row["content"],
                "metadata": row["metadata"] or {},
                "source_version": int(row["source_version"]),
                "embedding_model": row["embedding_model"],
                "updated_at": to_iso_z(row["updated_at"]),
            }
            for row in rows
        ]

    def get_index_stats(self, conn: Connection) -> dict[str, Any]:
        row = conn.execute(
            text(
                """
                SELECT
                    COUNT(*) AS total_chunks,
                    COUNT(DISTINCT source_id) FILTER (WHERE source_type = 'INCIDENT') AS indexed_incidents,
                    COUNT(DISTINCT source_id) FILTER (WHERE source_type <> 'INCIDENT') AS indexed_documents,
                    (SELECT COUNT(*) FROM assistance_requests WHERE status = 'COMPLETED') AS completed_incidents
                FROM knowledge_chunks
                """
            )
        ).mappings().first()
        if not row:
            return {
                "total_chunks": 0,
                "indexed_incidents": 0,
                "indexed_documents": 0,
                "completed_incidents": 0,
                "unindexed_completed_incidents": 0,
            }
        completed = int(row["completed_incidents"] or 0)
        indexed_inc = int(row["indexed_incidents"] or 0)
        return {
            "total_chunks": int(row["total_chunks"] or 0),
            "indexed_incidents": indexed_inc,
            "indexed_documents": int(row["indexed_documents"] or 0),
            "completed_incidents": completed,
            "unindexed_completed_incidents": max(0, completed - indexed_inc),
        }
