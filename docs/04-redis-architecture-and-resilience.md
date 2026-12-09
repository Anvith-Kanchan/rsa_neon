# 04 — Redis Architecture & Resilience

## Bounded Responsibilities
Redis is used strictly for four non-authoritative workloads:
1. **Event Transport:** Streams `rsa:events:v1` and `rsa:events:dlq` with consumer group `rsa-intelligence-workers`.
2. **Short-TTL Read Cache:** `rsa:cache:partners:list` and `rsa:cache:request:<id>` (default TTL 15s, actively invalidated on write and consumer events).
3. **Sliding-Window Rate Limiting:** Sorted-set key `rsa:ratelimit:<ip>:<bucket>` limiting high-cost creation and AI endpoints.
4. **Live SSE Push:** `/api/v1/events/stream` tails `rsa:events:v1` with `XREAD`, supports `Last-Event-ID` resume, and emits heartbeats.

## Degraded-Mode Behavior When Redis Is Down
| Capability | Behavior During Redis Outage |
|---|---|
| `POST /api/v1/requests`, `assign`, `status`, `cancel` | **Fully available.** Commits to PostgreSQL + `event_outbox`; outbox buffers events until Redis recovers. |
| `GET /api/v1/partners`, `GET /api/v1/requests/<id>` | **Fully available.** Cache misses fall through directly to PostgreSQL. |
| Rate Limiting | **Fail-open** with warning log so emergency roadside dispatch is never blocked. |
| `GET /api/v1/health/ready` | Returns `200 OK` with `"status": "degraded"` and `"redis": "degraded"`. |
| `GET /api/v1/events/stream` | Emits an SSE `degraded` event notifying UI to fall back to HTTP polling. |
| Outbox Backlog Catch-up | Once Redis returns, `outbox-publisher` drains queued rows automatically with zero event loss. |
