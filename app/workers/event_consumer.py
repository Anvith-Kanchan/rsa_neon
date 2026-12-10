from __future__ import annotations

import json
import logging
import signal
import time
from typing import Any

from app.config import Settings
from app.database import Database
from app.infrastructure.embeddings.provider import build_embedding_provider
from app.infrastructure.llm.provider import build_llm_provider
from app.infrastructure.redis.client import RedisRuntime
from app.repositories.outbox_repository import OutboxRepository
from app.services.intelligence_service import IntelligenceService

logger = logging.getLogger("acko.worker.event_consumer")


class EventConsumerWorker:
    """Redis Streams consumer group worker with idempotent processing, XAUTOCLAIM recovery, and DLQ."""

    def __init__(
        self,
        db: Database,
        redis_runtime: RedisRuntime,
        intelligence_service: IntelligenceService,
        *,
        outbox_repo: OutboxRepository | None = None,
        consumer_name: str = "worker-1",
        max_retries: int = 5,
        autoclaim_idle_ms: int = 30000,
    ) -> None:
        self.db = db
        self.redis = redis_runtime
        self.intelligence = intelligence_service
        self.outbox_repo = outbox_repo or OutboxRepository()
        self.consumer_name = consumer_name
        self.max_retries = max_retries
        self.autoclaim_idle_ms = autoclaim_idle_ms
        self._stop = False

    def request_stop(self) -> None:
        self._stop = True

    def _process_single_message(self, message_id: str, fields: dict[str, str]) -> str:
        event_id = fields.get("event_id", "").strip()
        event_type = fields.get("event_type", "").strip()
        aggregate_id = fields.get("aggregate_id", "").strip()

        if not event_id:
            self.redis.publish_dlq(
                original_stream_id=message_id,
                fields=fields,
                error_message="Malformed stream message: missing event_id",
                attempts=1,
            )
            self.redis.ack_event(message_id)
            return "dlq"

        with self.db.read_connection() as conn:
            already = self.outbox_repo.is_event_processed(
                conn, event_id=event_id, consumer_name=self.redis.consumer_group
            )
        if already:
            self.redis.ack_event(message_id)
            return "duplicate_skipped"

        try:
            payload = json.loads(fields.get("payload") or "{}")
            request_id = str(payload.get("request_id") or aggregate_id)

            if event_type == "REQUEST_COMPLETED" and request_id:
                self.intelligence.index_incident(request_id)

            if request_id:
                self.redis.invalidate_request_cache(request_id)
            if event_type in {"PARTNER_ASSIGNED", "REQUEST_COMPLETED", "REQUEST_CANCELLED"}:
                self.redis.invalidate_partner_cache()

            with self.db.write_transaction() as conn:
                self.outbox_repo.record_event_processed(
                    conn,
                    event_id=event_id,
                    consumer_name=self.redis.consumer_group,
                    event_type=event_type,
                )

            self.redis.ack_event(message_id)
            logger.info("event_processed event_id=%s event_type=%s request_id=%s", event_id, event_type, request_id)
            return "processed"
        except Exception as exc:
            deliveries = self.redis.get_delivery_count(message_id)
            logger.warning(
                "Event processing failed event_id=%s msg_id=%s deliveries=%s/%s error_type=%s",
                event_id,
                message_id,
                deliveries,
                self.max_retries,
                type(exc).__name__,
            )
            if deliveries >= self.max_retries:
                self.redis.publish_dlq(
                    original_stream_id=message_id,
                    fields=fields,
                    error_message=f"{type(exc).__name__}: event processing failed",
                    attempts=deliveries,
                )
                self.redis.ack_event(message_id)
                return "dlq"
            return "retry_pending"

    def run_once(self, *, block_ms: int = 200, count: int = 20) -> dict[str, int]:
        self.redis.ensure_consumer_group()
        stats = {"processed": 0, "duplicate_skipped": 0, "dlq": 0, "retry_pending": 0}

        reclaimed = self.redis.autoclaim_stale_pending(
            consumer_name=self.consumer_name,
            min_idle_ms=self.autoclaim_idle_ms,
            count=count,
        )
        fresh = self.redis.read_group(
            consumer_name=self.consumer_name,
            count=count,
            block_ms=block_ms,
        )
        for message_id, fields in reclaimed + fresh:
            outcome = self._process_single_message(message_id, fields)
            stats[outcome] = stats.get(outcome, 0) + 1
        return stats

    def run_forever(self) -> None:
        logger.info(
            "EventConsumerWorker started (group=%s, consumer=%s).",
            self.redis.consumer_group,
            self.consumer_name,
        )
        while not self._stop:
            try:
                self.run_once(block_ms=1000, count=20)
            except Exception as exc:
                logger.warning(
                    "EventConsumerWorker loop degraded (error_type=%s); retrying in 2s.",
                    type(exc).__name__,
                )
                time.sleep(2.0)
        logger.info("EventConsumerWorker stopped cleanly.")


def main() -> int:
    settings = Settings.from_env()
    logging.basicConfig(
        level=getattr(logging, settings.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    db = Database(settings.database_url)
    redis_runtime = RedisRuntime(
        settings.redis_url,
        event_stream=settings.redis_event_stream,
        dlq_stream=settings.redis_dlq_stream,
        consumer_group=settings.redis_consumer_group,
    )
    embedding_provider = build_embedding_provider(settings)
    llm_provider = build_llm_provider(settings)
    intelligence = IntelligenceService(
        db,
        embedding_provider=embedding_provider,
        llm_provider=llm_provider,
        rag_min_similarity=settings.rag_min_similarity,
    )
    worker = EventConsumerWorker(
        db,
        redis_runtime,
        intelligence,
        consumer_name=settings.redis_consumer_name,
        max_retries=settings.worker_max_retries,
        autoclaim_idle_ms=settings.worker_autoclaim_idle_ms,
    )

    def _handle_sig(_signum, _frame):
        worker.request_stop()

    signal.signal(signal.SIGINT, _handle_sig)
    signal.signal(signal.SIGTERM, _handle_sig)
    try:
        worker.run_forever()
    finally:
        redis_runtime.close()
        db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
