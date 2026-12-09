# Real-time Event Delivery

The business transaction writes the request/status change and an outbox row atomically in PostgreSQL. The outbox publisher leases due rows and publishes to Redis Streams. Background consumers use a Redis consumer group, PostgreSQL processed-event deduplication, stale-pending recovery and a dead-letter stream.

Browser SSE subscribers do not join the worker consumer group. Each subscriber uses independent stream-read semantics so multiple dispatcher tabs can receive the same event. `Last-Event-ID` resumes from a Redis stream ID only while that entry remains retained. When the requested cursor predates the oldest retained entry, the stream emits a `replay_gap` event with the oldest available ID; the browser should refresh canonical state. Redis stream retention is not a durable audit log; request status history and PostgreSQL records remain the authoritative lifecycle history.

The browser uses bounded exponential reconnect backoff with jitter. If it receives `replay_gap`, it refreshes canonical request state through the API before continuing. Duplicate lifecycle events are handled idempotently. On Redis failure, the core PostgreSQL transaction path remains available; real-time delivery is degraded until Redis recovers.
