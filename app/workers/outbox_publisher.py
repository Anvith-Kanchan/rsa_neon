from __future__ import annotations

import logging
import signal
import time
import uuid
from typing import Any

from app.config import Settings
from app.database import Database
from app.infrastructure.redis.client import RedisRuntime
from app.repositories.outbox_repository import OutboxRepository

logger = logging.getLogger("acko.worker.outbox_publisher")


class OutboxPublisherWorker:
    """Polls PostgreSQL event_outbox with FOR UPDATE SKIP LOCKED and publishes to Redis Streams."""

    def __init__(
        self,
        db: Database,
        redis_runtime: RedisRuntime,
        *,
        outbox_repo: OutboxRepository | None = None,
        batch_size: int = 50,
        poll_interval_seconds: float = 1.0,
        max_backoff_seconds: int = 60,
    ) -> None:
        self.db = db
        self.redis = redis_runtime
        self.outbox_repo = outbox_repo or OutboxRepository()
        self.batch_size = batch_size
        self.poll_interval_seconds = poll_interval_seconds
        self.max_backoff_seconds = max_backoff_seconds
        self._stop = False
        self.lease_owner = f"outbox-{uuid.uuid4()}"

    def request_stop(self) -> None:
        self._stop = True

    def run_once(self) -> dict[str, int]:
        stats = {"claimed": 0, "published": 0, "failed": 0, "lease_lost": 0}
        # Claim and commit before any Redis network operation. A worker crash leaves a
        # bounded lease that another worker can recover after expiry.
        with self.db.write_transaction() as conn:
            batch = self.outbox_repo.claim_unpublished_batch(
                conn,
                lease_owner=self.lease_owner,
                limit=self.batch_size,
                lease_seconds=60,
            )
        stats["claimed"] = len(batch)

        for event in batch:
            try:
                message_id = self.redis.publish_stream_event(
                    event_id=event["event_id"],
                    aggregate_type=event["aggregate_type"],
                    aggregate_id=event["aggregate_id"],
                    event_type=event["event_type"],
                    payload=event["payload"],
                    created_at=event["created_at"],
                )
            except Exception as exc:
                with self.db.write_transaction() as conn:
                    updated = self.outbox_repo.mark_publish_failure(
                        conn,
                        event_id=event["event_id"],
                        error_message=f"{type(exc).__name__}: outbox publication failed",
                        current_attempts=int(event.get("attempts", 0)),
                        max_backoff_seconds=self.max_backoff_seconds,
                        lease_owner=self.lease_owner,
                    )
                stats["failed"] += int(updated)
                stats["lease_lost"] += int(not updated)
                logger.warning(
                    "Outbox publish failed event_id=%s attempt=%s lease_updated=%s error_type=%s",
                    event["event_id"],
                    int(event.get("attempts", 0)) + 1,
                    updated,
                    type(exc).__name__,
                )
            else:
                with self.db.write_transaction() as conn:
                    updated = self.outbox_repo.mark_published(
                        conn,
                        event_id=event["event_id"],
                        stream_message_id=message_id,
                        lease_owner=self.lease_owner,
                    )
                stats["published"] += int(updated)
                stats["lease_lost"] += int(not updated)
        return stats

    def run_forever(self) -> None:
        logger.info("OutboxPublisherWorker started (batch=%s, poll=%.2fs).", self.batch_size, self.poll_interval_seconds)
        while not self._stop:
            try:
                stats = self.run_once()
                if stats["published"] > 0:
                    logger.info("Outbox batch published: %s", stats)
            except Exception as exc:
                logger.error("Outbox poll loop error_type=%s", type(exc).__name__)
            time.sleep(self.poll_interval_seconds)
        logger.info("OutboxPublisherWorker stopped cleanly.")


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
    worker = OutboxPublisherWorker(
        db,
        redis_runtime,
        batch_size=settings.outbox_batch_size,
        poll_interval_seconds=settings.outbox_poll_interval_seconds,
        max_backoff_seconds=settings.outbox_max_backoff_seconds,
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
