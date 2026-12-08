# Architecture Explanation

## 1. Design Philosophy
Roadside assistance dispatch is a **high-integrity transactional workflow**, not a distributed data-pipeline problem. Keeping the system as a single modular monolith with a strict layered architecture (`API → Service → Domain + Repository → SQLite`) eliminates cross-service consistency bugs while making every business rule deterministic, atomic, and easy to test.

## 2. Layer Responsibilities

1. **Transport / API Layer (`app/api/routes.py`)**
   - Matches HTTP routes via Werkzeug `Map`/`Rule`.
   - Enforces a 64 KB JSON body limit, validates JSON syntax, and runs Pydantic v2 schemas before calling the service layer.
   - Maps domain exceptions (`AppError` hierarchy) to consistent JSON error payloads with machine-readable error codes (`POLICY_NO_RSA_COVERAGE`, `PARTNER_CAPACITY_EXCEEDED`, `IDEMPOTENCY_CONFLICT`, etc.).
   - Attaches security headers (`X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Content-Security-Policy`, `Cache-Control: no-store`) and `X-Request-ID`.

2. **Domain Layer (`app/domain/`)**
   - `models.py`: Enums (`PolicyStatus`, `IssueType`, `RequestStatus`) and Pydantic v2 validation/normalization models with `extra="forbid"`.
   - `state_machine.py`: Pure, side-effect-free transition matrix governing valid lifecycle paths and terminal immutability.
   - `errors.py`: Structured exception classes decoupled from HTTP transport internals.

3. **Service Layer (`app/services/assist_service.py`)**
   - Owns transaction boundaries (`db.write_transaction()`).
   - Coordinates policy eligibility, SHA-256 idempotency verification, partner matching, atomic partner assignment, status updates, and audit log insertion.

4. **Repository & Persistence Layer (`app/repositories/`, `app/database.py`)**
   - Parameterized SQL statements only—zero string interpolation of user values.
   - SQLite configured with `PRAGMA foreign_keys = ON`, `PRAGMA journal_mode = WAL`, `PRAGMA busy_timeout = 15000`, and `isolation_level = None` so `BEGIN IMMEDIATE` acquires the write lock upfront.

## 3. Concurrency Model (Preventing Over-Allocation)
A naive read-then-write implementation fails under concurrent dispatchers:
- Dispatcher A reads `P-01 active = 0 < 1`.
- Dispatcher B reads `P-01 active = 0 < 1`.
- Both commit `ASSIGNED`, resulting in `2/1` active jobs for `P-01`.

Our system prevents this in two complementary ways:
1. **Serialized Write Lock Acquisition**: `assign_partner()` opens a `BEGIN IMMEDIATE` transaction before reading either the request's status or the partner's active count. Only one writer can hold SQLite's RESERVED lock at a time; concurrent writers wait cleanly up to `busy_timeout` (with jittered retry on transient lock contention) and then read the newly committed state.
2. **Derived Capacity**: Active capacity is always queried directly from `assistance_requests WHERE assigned_partner_id = ? AND status IN ('ASSIGNED', 'EN_ROUTE', 'ARRIVED')`. There is no denormalized counter to go stale.

This simultaneously prevents:
- Assigning a partner beyond their capacity (`409 PARTNER_CAPACITY_EXCEEDED`),
- Two dispatchers assigning two different partners to the same `OPEN` request (`409 INVALID_STATE_TRANSITION`), and
- Assign-vs-cancel races leaving leaked partner capacity.

## 4. Production Scaling Path (10x–100x Traffic)
Because SQL is isolated inside `AssistRepository` and transactions are encapsulated in `Database`:
- **Database Migration to PostgreSQL**: Swap SQLite `BEGIN IMMEDIATE` (DB-wide write serialization) for PostgreSQL row-level locking (`SELECT capacity FROM service_partners WHERE partner_id = $1 FOR UPDATE` and `SELECT status FROM assistance_requests WHERE request_id = $1 FOR UPDATE`), enabling parallel assignments across distinct partners.
- **Horizontal App Scaling**: Run multiple stateless WSGI workers behind `gunicorn` + a load balancer; all shared state (idempotency keys, requests, audit logs, partner capacity) lives in the relational database.
- **Authentication & RBAC**: Add JWT/session middleware separating customer policy-scoped tokens from dispatcher ops roles without changing service-layer business rules.
