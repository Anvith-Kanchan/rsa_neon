# Production security verification matrix

This matrix records the controls implemented in `final-production`, the tests that provide evidence, and the boundaries that remain outside this repository. It is an engineering verification record, not an OWASP certification or penetration-test report.

## OWASP Top 10:2025

| OWASP area | Implementation in this branch | Verification / remaining boundary |
|---|---|---|
| A01 Broken Access Control | Role-based endpoint access, customer policy scoping, separate DB logins and least-privilege table grants | PostgreSQL runtime smoke asserts effective API/outbox/worker privileges; API integration tests exercise role and policy denials |
| A02 Security Misconfiguration | Production fail-fast settings, no public DB/Redis ports, non-root/read-only/cap-drop containers, restrictive headers, demo reset disabled | Merged production Compose validation and real production runtime smoke; external ingress/WAF still required |
| A03 Software Supply Chain Failures | Dependency pinning/ranges, pip-audit, Bandit, CodeQL, Dependabot configuration, immutable embedding revision | Dependency audit and CodeQL jobs; SBOM signing/image provenance and registry admission remain release-platform work |
| A04 Cryptographic Failures | SHA-256 token hashes, constant-time verification, mounted secrets, TLS/HSTS deployment requirement | Auth/security tests and runtime secret checks; database encryption-at-rest and TLS termination are deployment responsibilities |
| A05 Injection | SQLAlchemy parameterized queries, strict Pydantic/HTTP input validation, bounded JSON bodies, escaped browser rendering | Python integration tests and Bandit; production DAST/API fuzzing remains recommended |
| A06 Insecure Design | Service-specific database and Redis identities, customer policy boundary, transactional outbox, idempotency and capacity state machine | Race/idempotency/authorization integration tests and runtime privilege checks |
| A07 Authentication Failures | Expiring hash-only bearer tokens, token registry limits, separate invalid-token throttle, route roles | Security unit and integration tests; federated SSO/MFA should be provided by an OIDC identity gateway for workforce users |
| A08 Software/Data Integrity Failures | Alembic migrations, outbox/event receipts, pinned model revision, explicit migration/runtime roles | Migration drift checks and end-to-end event/worker tests; signed build artifacts remain a release pipeline responsibility |
| A09 Security Logging & Alerting Failures | Request IDs, structured operational logs, no raw IP in Redis rate-limit keys, sanitised production exception/worker errors | Log redaction assertions and CI; central log retention, SIEM correlation, paging and response drills remain external |
| A10 Mishandling Exceptional Conditions | Bounded SSE, strict numeric query limits, fail-closed auth throttles, Redis degradation boundaries, generic production 500 responses | SSE disconnect/load tests, invalid-input tests and Redis outage tests |

## OWASP API Security Top 10:2023

| API risk | Relevant controls | Evidence |
|---|---|---|
| API1 BOLA | Policy-scoped customer request reads, history and cancellation | Policy-scope integration tests |
| API2 Broken Authentication | Hashed/expiring tokens, constant-time compare, auth-failure throttle | Security unit/integration tests |
| API3 Broken Object Property Level Authorization | Explicit request DTOs, strict validation, role-filtered fields and redacted incident responses | Validation and redaction tests |
| API4 Unrestricted Resource Consumption | Request body caps, route-specific limits, ingestion hourly limit, bounded SSE, analytics range/limit bounds | HTTP limit, SSE and abuse-control tests |
| API5 Broken Function Level Authorization | Endpoint-level role map; admin-only operational/security routes | Role matrix integration tests |
| API6 Unrestricted Access to Sensitive Business Flows | State-machine transitions, idempotency and partner-capacity locking | Concurrent lifecycle and idempotency tests |
| API7 Server-Side Request Forgery | No user-controlled arbitrary fetch/URL execution in current API flows; provider endpoints are operator configuration | Review boundary; still include SSRF cases in external DAST if URL-fetching features are added |
| API8 Security Misconfiguration | Production Compose network/secret/profile checks and secure headers | Production config and runtime smoke |
| API9 Improper Inventory Management | Explicit route map and documented API contract | Static review; add API inventory diff review to release procedure |
| API10 Unsafe Consumption of APIs | Provider timeouts, bounded inputs and external provider config | Provider unit tests; external model/provider contract monitoring remains operational |

## CI evidence

The branch CI is intended to run:
- Windows Python compilation, Python unit tests and Node frontend smoke tests.
- Linux Docker Compose with PostgreSQL/pgvector and Redis, Alembic drift verification, Python integration tests, knowledge ingestion and HNSW benchmark.
- Production Compose isolation validation.
- A separate production runtime smoke using temporary independent PostgreSQL/Redis credentials, checking the live API, HSTS/CSP, synthetic-demo denial, current database identities and effective table privileges.
- `pip-audit` against runtime and CI requirement sets, Bandit, and CodeQL for Python and JavaScript.

## Residual deployment work

A production deployment still needs trusted TLS termination, WAF/edge abuse rules, strict ingress forwarding-header policy, SSO/MFA for workforce identities, a secrets manager, encrypted managed database storage, backups/PITR with restore drills, egress allow-lists, central log retention/alert routing and an incident-response process. Run an independent DAST/API authorization assessment and review the deployed stack against OWASP ASVS 5.0 before declaring it production approved.
