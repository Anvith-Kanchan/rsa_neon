from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection

from app.infrastructure.postgres.connection import to_iso_z, utc_now


class OutboxRepository:
    """Repository managing transactional outbox records and idempotent event consumption."""

    def insert_event(
        self,
        conn: Connection,
        *,
        aggregate_type: str,
        aggregate_id: str,
        event_type: str,
        payload: dict[str, Any],
        created_at: datetime | None = None,
        event_id: str | None = None,
    ) -> str:
        eid = event_id or str(uuid.uuid4())
        ts = created_at or utc_now()
        conn.execute(
            text(
                """
                INSERT INTO event_outbox (
                    event_id, aggregate_type, aggregate_id, event_type,
                    payload, created_at, attempts, next_attempt_at
                ) VALUES (
                    :event_id, :aggregate_type, :aggregate_id, :event_type,
                    CAST(:payload AS jsonb), :created_at, 0, :next_attempt_at
                )
                """
            ),
            {
                "event_id": eid,
                "aggregate_type": aggregate_type,
                "aggregate_id": aggregate_id,
                "event_type": event_type,
                "payload": json.dumps(payload, ensure_ascii=False),
                "created_at": ts,
                "next_attempt_at": ts,
            },
        )
        return eid

    def claim_unpublished_batch(
        self,
        conn: Connection,
        *,
        lease_owner: str,
        limit: int = 50,
        lease_seconds: int = 60,
    ) -> list[dict[str, Any]]:
        """Claim due events briefly; the caller commits before contacting Redis."""
        rows = conn.execute(
            text(
                """
                WITH candidates AS (
                    SELECT event_id
                    FROM event_outbox
                    WHERE published_at IS NULL
                      AND next_attempt_at <= NOW()
                      AND (lease_expires_at IS NULL OR lease_expires_at <= NOW())
                    ORDER BY created_at ASC
                    LIMIT :limit
                    FOR UPDATE SKIP LOCKED
                )
                UPDATE event_outbox AS outbox
                SET lease_owner = :lease_owner,
                    lease_expires_at = NOW() + make_interval(secs => :lease_seconds)
                FROM candidates
                WHERE outbox.event_id = candidates.event_id
                RETURNING
                    outbox.event_id::text AS event_id,
                    outbox.aggregate_type,
                    outbox.aggregate_id,
                    outbox.event_type,
                    outbox.payload,
                    outbox.created_at,
                    outbox.attempts,
                    outbox.last_error
                """
            ),
            {"limit": limit, "lease_owner": lease_owner, "lease_seconds": lease_seconds},
        ).mappings().all()
        results: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            item["created_at"] = to_iso_z(item["created_at"])
            results.append(item)
        return results

    def mark_published(
        self,
        conn: Connection,
        *,
        event_id: str,
        stream_message_id: str,
        published_at: datetime | None = None,
        lease_owner: str,
    ) -> bool:
        result = conn.execute(
            text(
                """
                UPDATE event_outbox
                SET published_at = :published_at,
                    attempts = attempts + 1,
                    last_error = NULL,
                    stream_message_id = :stream_message_id,
                    lease_owner = NULL,
                    lease_expires_at = NULL
                WHERE event_id = :event_id
                  AND lease_owner = :lease_owner
                  AND published_at IS NULL
                """
            ),
            {
                "event_id": event_id,
                "published_at": published_at or utc_now(),
                "stream_message_id": stream_message_id,
                "lease_owner": lease_owner,
            },
        )
        return (result.rowcount or 0) == 1

    def mark_publish_failure(
        self,
        conn: Connection,
        *,
        event_id: str,
        error_message: str,
        current_attempts: int,
        max_backoff_seconds: int = 60,
        lease_owner: str,
    ) -> bool:
        next_attempts = current_attempts + 1
        backoff = min(max_backoff_seconds, 2 ** min(next_attempts, 6))
        next_attempt_at = utc_now() + timedelta(seconds=backoff)
        result = conn.execute(
            text(
                """
                UPDATE event_outbox
                SET attempts = :attempts,
                    next_attempt_at = :next_attempt_at,
                    last_error = :last_error,
                    lease_owner = NULL,
                    lease_expires_at = NULL
                WHERE event_id = :event_id
                  AND lease_owner = :lease_owner
                  AND published_at IS NULL
                """
            ),
            {
                "event_id": event_id,
                "attempts": next_attempts,
                "next_attempt_at": next_attempt_at,
                "last_error": error_message[:500],
                "lease_owner": lease_owner,
            },
        )
        return (result.rowcount or 0) == 1

    def is_event_processed(self, conn: Connection, *, event_id: str, consumer_name: str) -> bool:
        exists = conn.execute(
            text(
                """
                SELECT EXISTS(
                    SELECT 1 FROM processed_events
                    WHERE event_id = :event_id AND consumer_name = :consumer_name
                )
                """
            ),
            {"event_id": event_id, "consumer_name": consumer_name},
        ).scalar()
        return bool(exists)

    def record_event_processed(
        self,
        conn: Connection,
        *,
        event_id: str,
        consumer_name: str,
        event_type: str,
    ) -> bool:
        res = conn.execute(
            text(
                """
                INSERT INTO processed_events (event_id, consumer_name, event_type, processed_at)
                VALUES (:event_id, :consumer_name, :event_type, NOW())
                ON CONFLICT (event_id, consumer_name) DO NOTHING
                """
            ),
            {
                "event_id": event_id,
                "consumer_name": consumer_name,
                "event_type": event_type,
            },
        )
        return (res.rowcount or 0) > 0

    def get_outbox_stats(self, conn: Connection) -> dict[str, Any]:
        row = conn.execute(
            text(
                """
                SELECT
                    COUNT(*) FILTER (WHERE published_at IS NULL) AS backlog_count,
                    COUNT(*) FILTER (WHERE published_at IS NULL AND last_error IS NOT NULL) AS failed_pending_count,
                    COUNT(*) FILTER (WHERE published_at IS NOT NULL) AS published_count,
                    COALESCE(SUM(attempts) FILTER (WHERE last_error IS NOT NULL), 0) AS total_retry_attempts,
                    EXTRACT(EPOCH FROM (NOW() - MIN(created_at) FILTER (WHERE published_at IS NULL))) AS oldest_unpublished_age_seconds
                FROM event_outbox
                """
            )
        ).mappings().first()
        if not row:
            return {
                "backlog_count": 0,
                "failed_pending_count": 0,
                "published_count": 0,
                "total_retry_attempts": 0,
                "oldest_unpublished_age_seconds": 0.0,
            }
        return {
            "backlog_count": int(row["backlog_count"] or 0),
            "failed_pending_count": int(row["failed_pending_count"] or 0),
            "published_count": int(row["published_count"] or 0),
            "total_retry_attempts": int(row["total_retry_attempts"] or 0),
            "oldest_unpublished_age_seconds": round(float(row["oldest_unpublished_age_seconds"] or 0.0), 3),
        }

    def list_recent_events(self, conn: Connection, *, limit: int = 20) -> list[dict[str, Any]]:
        rows = conn.execute(
            text(
                """
                SELECT
                    event_id::text AS event_id,
                    aggregate_type,
                    aggregate_id,
                    event_type,
                    payload,
                    created_at,
                    published_at,
                    stream_message_id
                FROM event_outbox
                ORDER BY created_at DESC
                LIMIT :limit
                """
            ),
            {"limit": limit},
        ).mappings().all()
        return [
            {
                "event_id": r["event_id"],
                "aggregate_type": r["aggregate_type"],
                "aggregate_id": r["aggregate_id"],
                "event_type": r["event_type"],
                "payload": r["payload"],
                "created_at": to_iso_z(r["created_at"]),
                "published_at": to_iso_z(r["published_at"]),
                "stream_message_id": r["stream_message_id"],
            }
            for r in rows
        ]
