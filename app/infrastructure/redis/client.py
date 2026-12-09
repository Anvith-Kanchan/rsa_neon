from __future__ import annotations

import json
import logging
import time
from typing import Any

import redis
from redis.exceptions import RedisError, ResponseError

logger = logging.getLogger("acko.redis")


class RedisRuntime:
    """Resilient Redis adapter for Streams, short-lived cache, sliding-window rate limits, and SSE."""

    def __init__(
        self,
        redis_url: str,
        *,
        event_stream: str = "rsa:events:v1",
        dlq_stream: str = "rsa:events:dlq",
        consumer_group: str = "rsa-intelligence-workers",
        default_cache_ttl_seconds: int = 15,
    ) -> None:
        self.redis_url = redis_url
        self.event_stream = event_stream
        self.dlq_stream = dlq_stream
        self.consumer_group = consumer_group
        self.default_cache_ttl_seconds = default_cache_ttl_seconds
        self._client = redis.Redis.from_url(
            redis_url,
            decode_responses=True,
            socket_connect_timeout=1.5,
            socket_timeout=2.0,
            retry_on_timeout=False,
        )

    @property
    def client(self) -> redis.Redis:
        return self._client

    def ping(self) -> bool:
        try:
            return bool(self._client.ping())
        except RedisError as exc:
            logger.debug("Redis ping failed: %s", exc)
            return False

    def get_json(self, key: str) -> Any | None:
        try:
            raw = self._client.get(key)
            return json.loads(raw) if raw is not None else None
        except (RedisError, ValueError) as exc:
            logger.debug("Redis cache get degraded for %s: %s", key, exc)
            return None

    def set_json(self, key: str, value: Any, *, ttl_seconds: int | None = None) -> bool:
        try:
            ttl = ttl_seconds if ttl_seconds is not None else self.default_cache_ttl_seconds
            self._client.setex(key, ttl, json.dumps(value, ensure_ascii=False))
            return True
        except RedisError as exc:
            logger.debug("Redis cache set degraded for %s: %s", key, exc)
            return False

    def delete_keys(self, *keys: str) -> None:
        if not keys:
            return
        try:
            self._client.delete(*keys)
        except RedisError as exc:
            logger.debug("Redis cache delete degraded: %s", exc)

    def invalidate_partner_cache(self) -> None:
        self.delete_keys("rsa:cache:partners:list")

    def analytics_cache_version(self) -> int:
        try:
            return int(self._client.get("rsa:cache:analytics:version") or 0)
        except (RedisError, TypeError, ValueError) as exc:
            logger.debug("Analytics cache version unavailable; bypassing cache: %s", exc)
            return 0

    def invalidate_analytics_cache(self) -> None:
        try:
            self._client.incr("rsa:cache:analytics:version")
        except RedisError as exc:
            logger.debug("Analytics cache invalidation degraded: %s", exc)

    def invalidate_request_cache(self, request_id: str) -> None:
        self.delete_keys(f"rsa:cache:request:{request_id}")

    def check_rate_limit(
        self,
        *,
        bucket: str,
        limit: int,
        window_seconds: int = 60,
        fail_closed: bool = False,
    ) -> tuple[bool, int, int]:
        if limit <= 0:
            return True, 0, window_seconds
        key = f"rsa:ratelimit:{bucket}"
        now_ms = int(time.time() * 1000)
        window_start = now_ms - (window_seconds * 1000)
        member = f"{now_ms}-{time.monotonic_ns()}"
        try:
            pipe = self._client.pipeline(transaction=True)
            pipe.zremrangebyscore(key, 0, window_start)
            pipe.zadd(key, {member: now_ms})
            pipe.zcard(key)
            pipe.expire(key, window_seconds + 5)
            _, _, count, _ = pipe.execute()
            remaining = max(0, limit - int(count))
            return int(count) <= limit, remaining, window_seconds
        except RedisError as exc:
            logger.warning("Rate limiter unavailable (Redis): %s", exc)
            if fail_closed:
                raise
            return True, limit, window_seconds

    def ensure_consumer_group(self, *, stream: str | None = None, group: str | None = None) -> None:
        stream_name = stream or self.event_stream
        group_name = group or self.consumer_group
        try:
            self._client.xgroup_create(name=stream_name, groupname=group_name, id="0", mkstream=True)
        except ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise

    def publish_stream_event(
        self,
        *,
        event_id: str,
        aggregate_type: str,
        aggregate_id: str,
        event_type: str,
        payload: dict[str, Any],
        created_at: str,
        stream: str | None = None,
    ) -> str:
        stream_name = stream or self.event_stream
        fields = {
            "event_id": event_id,
            "aggregate_type": aggregate_type,
            "aggregate_id": aggregate_id,
            "event_type": event_type,
            "payload": json.dumps(payload, ensure_ascii=False),
            "created_at": created_at,
        }
        return str(self._client.xadd(stream_name, fields, maxlen=10000, approximate=True))

    def publish_dlq(
        self,
        *,
        original_stream_id: str,
        fields: dict[str, Any],
        error_message: str,
        attempts: int,
    ) -> str:
        dlq_fields = {
            "original_stream_id": original_stream_id,
            "event_id": str(fields.get("event_id", "")),
            "event_type": str(fields.get("event_type", "")),
            "aggregate_id": str(fields.get("aggregate_id", "")),
            "payload": str(fields.get("payload", "{}")),
            "attempts": str(attempts),
            "error": error_message[:500],
            "failed_at": str(int(time.time())),
        }
        return str(self._client.xadd(self.dlq_stream, dlq_fields, maxlen=5000, approximate=True))

    def read_group(
        self,
        *,
        consumer_name: str,
        count: int = 10,
        block_ms: int = 1000,
    ) -> list[tuple[str, dict[str, str]]]:
        response = self._client.xreadgroup(
            groupname=self.consumer_group,
            consumername=consumer_name,
            streams={self.event_stream: ">"},
            count=count,
            block=block_ms,
        )
        items: list[tuple[str, dict[str, str]]] = []
        for _stream, entries in response or []:
            for message_id, fields in entries:
                items.append((str(message_id), dict(fields)))
        return items

    def autoclaim_stale_pending(
        self,
        *,
        consumer_name: str,
        min_idle_ms: int = 30000,
        count: int = 10,
    ) -> list[tuple[str, dict[str, str]]]:
        try:
            res = self._client.xautoclaim(
                name=self.event_stream,
                groupname=self.consumer_group,
                consumername=consumer_name,
                min_idle_time=min_idle_ms,
                start_id="0-0",
                count=count,
            )
            entries = res[1] if isinstance(res, (list, tuple)) and len(res) >= 2 else []
            return [(str(msg_id), dict(fields)) for msg_id, fields in entries if fields]
        except RedisError as exc:
            logger.debug("XAUTOCLAIM skipped: %s", exc)
            return []

    def ack_event(self, message_id: str) -> None:
        self._client.xack(self.event_stream, self.consumer_group, message_id)

    def get_delivery_count(self, message_id: str) -> int:
        try:
            pending = self._client.xpending_range(
                name=self.event_stream,
                groupname=self.consumer_group,
                min=message_id,
                max=message_id,
                count=1,
            )
            if pending:
                return int(pending[0].get("times_delivered", 1))
        except RedisError:
            pass
        return 1

    def read_stream_since(
        self,
        *,
        last_id: str = "$",
        count: int = 20,
        block_ms: int = 5000,
    ) -> list[tuple[str, dict[str, str]]]:
        response = self._client.xread(
            streams={self.event_stream: last_id},
            count=count,
            block=block_ms,
        )
        items: list[tuple[str, dict[str, str]]] = []
        for _stream, entries in response or []:
            for message_id, fields in entries:
                items.append((str(message_id), dict(fields)))
        return items

    def get_stream_bounds(self) -> dict[str, str] | None:
        """Return retained stream boundaries for explicit SSE replay-gap detection."""
        try:
            info = self._client.xinfo_stream(self.event_stream)
            first = info.get("first-entry")
            last = info.get("last-entry")
            if not first or not last:
                return None
            return {"oldest_id": str(first[0]), "newest_id": str(last[0])}
        except ResponseError as exc:
            if "no such key" in str(exc).lower():
                return None
            logger.debug("Redis stream bounds unavailable: %s", exc)
            return None
        except RedisError as exc:
            logger.debug("Redis stream bounds degraded: %s", exc)
            return None

    def get_stream_stats(self) -> dict[str, Any]:
        if not self.ping():
            return {
                "available": False,
                "stream_length": None,
                "dlq_length": None,
                "consumer_group_pending": None,
            }
        try:
            stream_len = int(self._client.xlen(self.event_stream))
            dlq_len = int(self._client.xlen(self.dlq_stream))
            pending_count = 0
            try:
                summary = self._client.xpending(self.event_stream, self.consumer_group)
                pending_count = int(summary.get("pending", 0)) if isinstance(summary, dict) else 0
            except ResponseError:
                pending_count = 0
            return {
                "available": True,
                "stream": self.event_stream,
                "stream_length": stream_len,
                "dlq_stream": self.dlq_stream,
                "dlq_length": dlq_len,
                "consumer_group": self.consumer_group,
                "consumer_group_pending": pending_count,
            }
        except RedisError as exc:
            logger.debug("Redis stream stats degraded: %s", exc)
            return {
                "available": False,
                "stream_length": None,
                "dlq_length": None,
                "consumer_group_pending": None,
            }

    def close(self) -> None:
        try:
            self._client.close()
        except Exception:
            pass
