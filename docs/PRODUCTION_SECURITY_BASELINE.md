# Production security baseline

This branch adds an enforceable production profile; it does not certify a deployment as OWASP-compliant. Controls are mapped to OWASP Top 10:2025, OWASP API Security Top 10:2023 and ASVS 5.0 themes.

## Identity and authorization
- Production refuses to start with auth disabled, plaintext bearer-token registries, no admin identity, missing secrets or invalid/expired token configurations.
- Production bearer tokens are high-entropy secrets stored as SHA-256 hashes. Raw values are emitted once by `python scripts/generate_api_tokens.py`; registry entries have unique IDs, roles, optional customer policy scopes and expiry within 90 days.
- Token comparison is constant-time; malformed, expired, overlong and whitespace-containing values are rejected.
- `GET /api/v1/session` returns role/workspace capabilities. UI hiding is not security: server route and object/policy checks remain authoritative.
- Customer operations remain policy-scoped on create, list, detail, history and cancel. Readiness and operational metrics are admin-only; public health is liveness-only.

## Separation and secrets
Production Compose uses mounted Docker secrets via `NAME_FILE`. Do not commit credentials or bake them into images.
- `rsa_migrator` owns schema objects and runs Alembic.
- `rsa_api` is the API runtime login. Partner assignment is serialized with transaction-scoped PostgreSQL advisory locks, so the API does not need `UPDATE` permission on `service_partners`.
- `rsa_outbox` / `rsa_outbox_runtime` can read and update only the transactional outbox.
- `rsa_event_worker` / `rsa_event_worker_runtime` can read request/history source rows and write knowledge-index/event-receipt rows, but cannot mutate dispatch requests or publish outbox records.
- PostgreSQL and Redis ports are not published. Redis disables the default ACL user and uses different least-privilege ACL users/URLs for API, outbox publisher and event worker. The outbox user is restricted to event-stream keys; the event worker is limited to stream keys and the request/partner cache keys it deletes. No pub/sub channel permissions are granted.
- Only the API receives the API token registry. Migration and worker components declare their component type and do not receive API bearer-token hashes.

## Request and transport security
JSON bodies are capped; non-JSON mutations are rejected. A global per-client rate limit applies to authenticated APIs. Production fails closed with HTTP 503 if Redis is unavailable. Rate-limit identity uses WSGI `REMOTE_ADDR`; ingress must overwrite forwarding headers. Responses include no-sniff, frame denial, strict referrer policy, CSP, COOP, CORP and restrictive permissions policy. HSTS is enabled in production behind trusted TLS ingress. Bearer tokens remain in per-tab `sessionStorage`; no cookie auth or permissive CORS is used.

## Boundaries
PostgreSQL remains authoritative; Redis is cache/stream/rate-limit only. Production disables demo reset and denies the synthetic analytics endpoint. Synthetic analytics is isolated. API, outbox and event worker use separate containers/logins. DB/Redis/migrations/outbox are internal; API is attached to a reverse-proxy edge; API and event worker join restricted egress. Containers run non-root, drop capabilities, enable no-new-privileges and use read-only root filesystems with bounded tmpfs.

## OWASP coverage
The detailed implementation-to-test mapping and external deployment boundaries are recorded in [PRODUCTION_SECURITY_TEST_MATRIX.md](PRODUCTION_SECURITY_TEST_MATRIX.md).

| Area | Controls |
|---|---|
| A01 Broken Access Control / API1, API5 | Route roles, session capabilities, policy/object authorization and tests |
| A02 Security Misconfiguration | Production fail-fast settings, reset disabled, minimal public health, headers and network segmentation |
| A03 Software Supply Chain Failures | Dependency audit CI and immutable model revision; SBOM/artifact signing remains release-pipeline work |
| A04 Cryptographic Failures | Hash-only API tokens, runtime secrets, TLS/HSTS deployment requirement |
| A05 Injection | Parameterized SQL, strict validation, JSON MIME/size checks, HTML escaping |
| A06 Insecure Design | Separate database identities, outbox/idempotency, no demo reset |
| A07 Authentication Failures | Fail-closed auth, token expiry, unique IDs and rotation guidance |
| A08 Software/Data Integrity Failures | Immutable model revision, migrations and CI; signed artifacts remain external release work |
| A09 Logging & Alerting Failures | Request IDs and operational metrics; production log retention/alerts are external |
| A10 Mishandling Exceptional Conditions | Generic 500s, fail-closed rate limit, bounded bodies and Redis degradation controls |

## Deployment prerequisites
Put the app behind a TLS reverse proxy/WAF. Restrict egress to configured providers. Use managed secrets, DB encryption-at-rest, backups/PITR, restore drills, centralized redacted logs, alert routing and incident response. Run external DAST/API authorization tests and ASVS review on the actual deployment. This repo cannot itself supply your WAF, certificate lifecycle, managed secret store, backups or independent penetration test.


## Embedding model supply-chain safeguards

The runtime dependency floor is `sentence-transformers>=6.3.0,<7.0`. The 6.3 release line requires Transformers 5.x, removing the earlier vulnerable 3.x/4.x resolution from the runtime dependency graph. The local encoder always passes `trust_remote_code=False` and the model revision remains pinned to an immutable commit. Do not change either safeguard to load an arbitrary model repository or writable model directory.


## Runtime identity separation

The production profile uses different PostgreSQL login/group identities for the HTTP API, outbox publisher, and intelligence event worker. The outbox publisher can read/update only `event_outbox`; it cannot select policies, customer assistance requests or status history. The intelligence worker can read request/history records and write `knowledge_chunks` and `processed_events`, but it cannot create or update requests or publish outbox rows. The API cannot use either worker login. These privileges are applied after migrations by `scripts/apply_runtime_db_grants.py`.

Production components declare `APP_COMPONENT` and only the API loads the API bearer-token registry. The migration and worker processes do not receive the API token secret. Rotate and revoke any legacy shared worker credential after migrating an existing PostgreSQL volume to the separated roles.

## Additional abuse controls

Invalid/expired bearer attempts receive a separate fail-closed Redis sliding-window limit, keyed by a one-way hash of the trusted ingress client address. Request creation, RAG queries and knowledge ingestion have their own limits; ingestion uses an hourly window. Rate-limit keys do not contain raw client IP addresses. Token registries are bounded by entry count and serialized size, and token subject/policy metadata is validated. The production analytics demo endpoint returns 404 and synthetic demo data is never seeded in a production deployment.

