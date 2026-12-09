# Live Dispatch Centre

The dispatcher console combines the existing request queue, partner eligibility workflow, audit history and Redis Streams event updates.

## Live delivery

- `GET /api/v1/events/stream` exposes authenticated Server-Sent Events to admins and dispatchers.
- Each browser reads the Redis stream independently with its own cursor; browsers are not competing members of the background worker's consumer group.
- Redis Streams carry events published from the PostgreSQL transactional outbox after the business transaction commits.
- `Last-Event-ID` is accepted as a stream cursor. Replay is bounded by Redis stream retention: if an ID has been trimmed, the server cannot reconstruct it from consumer-group acknowledgements.
- Heartbeats keep idle connections alive. Redis outages produce a degraded event and the client reconnects.
- The WSGI app caps SSE connections at 12 per worker. The Docker Gunicorn configuration uses two workers with 16 threads each, leaving four request threads per worker for normal API traffic; excess SSE clients receive HTTP 503 with `Retry-After: 5` and can reconnect.
- A disconnected/closed response releases its connection slot in the generator `finally` block.
- The browser refreshes authoritative API state; an event payload is not a replacement for PostgreSQL.

## Assignment correctness

Partner eligibility and capacity are computed by the existing transactional service. The UI displays the API's actual assignment response and reloads the request and partner list after conflicts. Redis is a delivery/cache layer and cannot authorize an assignment.

## Security

The stream is restricted to admin/dispatcher roles. Events contain operational identifiers and redacted payloads; customer contact details and vehicle registrations must not be broadcast.
