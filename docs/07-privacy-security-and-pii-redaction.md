# 07 — Privacy, Security & PII Redaction

## Strict PII Boundary
Operational assistance tickets necessarily contain customer PII (`contact_name`, `policy_holder_name`, `contact_phone`, `vehicle_registration`, `policy_id`) inside the authoritative PostgreSQL `assistance_requests` table.

**PII MUST NEVER leak into:**
1. `event_outbox.payload` or Redis Streams (`rsa:events:v1`, `rsa:events:dlq`)
2. `knowledge_chunks.content` or `knowledge_chunks.metadata` (pgvector embeddings)
3. External LLM prompts (`POST /api/v1/intelligence/ask`)

## Enforcement Mechanisms (`app/domain/redaction.py`)
- `build_non_pii_outbox_payload()` emits only operational identifiers (`request_id`, `issue_type`, `pincode`, `status`, `assigned_partner_id`, `version`, `actor_role`).
- `build_redacted_incident_document()` strips exact ticket identifiers (contact name, holder name, phone, vehicle registration, policy ID) and applies regex scrubbing for emails, phone numbers, Indian vehicle plates, and policy IDs before chunking and embedding.
- Automated tests in `tests/test_domain_unit.py` and `tests/test_integration_postgres_redis.py` assert that zero PII strings appear in outbox rows, Redis stream entries, or `knowledge_chunks`.

## Production Hardening Checklist
- Set `ALLOW_DEMO_RESET=false` in staging and production.
- Place an authenticated reverse proxy / API gateway in front of `/api/v1/*` with RBAC separating Customer vs Dispatcher vs Admin tokens.
- Enable TLS (`sslmode=require`) for PostgreSQL and `rediss://` for Redis in cloud deployments.


## Audit actor attribution

The HTTP layer derives the audit actor from the authenticated token principal. Client-supplied `actor` fields are ignored for assignment, status transitions, and cancellation. Customer access is scoped to the policy bound to their token.
