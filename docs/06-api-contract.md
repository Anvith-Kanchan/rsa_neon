# 06 — HTTP & SSE API Contract

## Transactional Core Endpoints
| Method & Path | Description | Status Codes |
|---|---|---|
| `GET /api/v1/health/live` | Liveness probe | `200` |
| `GET /api/v1/health/ready` | Readiness probe (Postgres authoritative, Redis degraded-aware) | `200`, `503` |
| `GET /api/v1/ops/metrics` | Outbox backlog, Redis stream/DLQ counts, pgvector chunk stats | `200` |
| `GET /api/v1/policies` | List seeded policies with RSA eligibility flag | `200` |
| `GET /api/v1/policies/<id>` | Get single policy | `200`, `404` |
| `GET /api/v1/partners` | List service partners with live active/available capacity | `200` |
| `GET /api/v1/partners/<id>` | Get single partner | `200`, `404` |
| `GET /api/v1/requests` | Filter requests by `policy_id`, `status`, `pincode`, `issue_type` | `200` |
| `POST /api/v1/requests` | Create request (`Idempotency-Key` header supported) | `201`, `200` (replay), `400`, `404`, `409`, `422`, `429` |
| `GET /api/v1/requests/<id>` | Fetch request with ordered `status_history` | `200`, `404` |
| `GET /api/v1/requests/<id>/eligible-partners` | Preview partner availability and eligibility; add `include_ineligible=true` for rejection reasons | `200`, `404` |
| `POST /api/v1/requests/<id>/assign` | Atomically assign eligible partner (`FOR UPDATE` lock) | `200`, `400`, `404`, `409`, `422` |
| `PATCH /api/v1/requests/<id>/status` | Transition `EN_ROUTE` → `ARRIVED` → `COMPLETED` | `200`, `400`, `404`, `409` |
| `POST /api/v1/requests/<id>/cancel` | Cancel while `OPEN` or `ASSIGNED` | `200`, `404`, `409` |

## Real-Time Events & AI Intelligence Endpoints
| Method & Path | Description |
|---|---|
| `GET /api/v1/events/stream` | Server-Sent Events stream from `rsa:events:v1` (`Last-Event-ID` resume supported) |
| `GET /api/v1/events/recent` | Recent outbox events directly from PostgreSQL (polling fallback) |
| `POST /api/v1/intelligence/search` | Hybrid pgvector semantic search with relational filters |
| `POST /api/v1/intelligence/ask` | Grounded RAG assistant with inline citations and optional `request_id` context |
| `POST /api/v1/intelligence/ingest` | Idempotently sync `knowledge_base/*.md` and backfill completed incidents |
| `POST /api/v1/admin/reset` | Reset demo state (guarded by `ALLOW_DEMO_RESET=true`) |


## Restored compatibility routes

- `GET /api/v1/requests/<id>/history` returns `{history, count}`.
- `POST /api/v1/requests/<id>/status` remains supported alongside `PATCH`.

The existing error identifiers remain stable: `POLICY_NO_RSA_COVERAGE`, `PARTNER_SERVICE_UNSUPPORTED`, and `IDEMPOTENCY_CONFLICT`. Idempotency keys are rejected if blank or longer than 128 characters. JSON request bodies are limited to 64 KiB.

## Authentication

All API endpoints except liveness and static frontend resources require a Bearer token when `AUTH_ENABLED=true`. Customer tokens are policy-scoped. Dispatcher and admin privileges are documented in `docs/11-authentication-and-release-hardening.md`. Demo reset requires an admin token and `ALLOW_DEMO_RESET=true`; the setting defaults to false.


## Legacy response-envelope compatibility

Legacy API responses retain the top-level `request_id` trace identifier, matching the `X-Request-ID` response header. The request-history route also returns `assistance_request_id` alongside `history` and `count`. The legacy `GET /api/v1/health` endpoint remains readable without a token; operational metrics and sensitive business endpoints still require role-scoped Bearer authentication.

The eligible-partner response retains the legacy `request_id` trace identifier and exposes the actual roadside-assistance resource identifier as `assistance_request_id`.

Malformed JSON retains the original `VALIDATION_ERROR` identifier. Unhandled application exceptions retain `INTERNAL_SERVER_ERROR`; payload-size failures use `PAYLOAD_TOO_LARGE`.


## Incident intelligence details

- `GET /api/v1/intelligence/incidents/{incident_id}` returns a PII-redacted incident summary and status-only lifecycle history.
- `POST /api/v1/intelligence/compare` accepts two to four distinct incident IDs and returns deterministic structured-field differences and exact shared symptom terms.
- `GET /api/v1/intelligence/sources/{source_id}?source_type=SOP|TROUBLESHOOTING|GUIDELINE` returns exact indexed operational-document chunks for citation inspection.
- Both routes require an admin or dispatcher role. Customer contact details, free-text audit notes and actor identifiers are not returned.

## Operational analytics

The following read-only analytics routes are restricted to the `admin` and `dispatcher` roles:

- `GET /api/v1/analytics/overview`
- `GET /api/v1/analytics/demand/trends` (`granularity=daily|weekly`)
- `GET /api/v1/analytics/demand/pincodes`
- `GET /api/v1/analytics/demand/issues`
- `GET /api/v1/analytics/partners/workload`
- `GET /api/v1/analytics/coverage`
- `GET /api/v1/analytics/forecast`

Date filters use `YYYY-MM-DD`; `date_from` and `date_to` are inclusive calendar dates and are limited to 367 days. Analytics are derived from PostgreSQL. Forecasts are labelled baselines and return insufficient-data status when a series does not meet the documented history threshold. Partner workload distinguishes current occupancy from historical utilisation.
