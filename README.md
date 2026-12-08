# ACKO Roadside Assist — Request & Dispatch Management System

A reliable, full-stack roadside assistance intake and operations dispatch application built to eliminate duplicate requests, invalid partner assignments, capacity over-allocation, and inconsistent status updates.

## What It Delivers

- **Customer Portal (`/`)**: Submit breakdown requests with automatic policy verification, idempotency replay/conflict testing, live status tracking, request history by policy ID, and eligible request cancellation (`OPEN` / `ASSIGNED`).
- **Operations Dispatcher Console (`/`)**: Filter incoming requests, inspect full details, discover eligible vs. ineligible partners (with explicit rejection reasons), assign partners with concurrency-safe capacity checks, advance valid service statuses, and audit complete status histories.
- **Persistent SQLite Storage**: Relational schema with foreign keys, `CHECK` constraints, WAL journaling, and normalized partner capability tables.
- **Zero-Friction Local Setup**: Lightweight Python 3.10+ layered monolith (`Werkzeug` + `Pydantic v2` + `sqlite3`) with no external build step or unnecessary microservices.

---

## Quick Start

### 1. Prerequisites
- Python **3.10+**

### 2. Install Dependencies
```bash
python3 -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

### 3. Run the Application
```bash
python run.py
```
Run this after activating `.venv`. On Windows, you can invoke its interpreter directly without activation:
```powershell
.\.venv\Scripts\python.exe run.py
```
The database (`data/roadside_assist.db`) is automatically created and seeded on first startup.

Open **http://127.0.0.1:8000** in your browser to use both the **Customer Portal** and **Dispatcher Console**.

Optional CLI flags:
```bash
python run.py --host 0.0.0.0 --port 8080 --reset-seed
```

### 4. Run the Automated Test Suite
```bash
python -m unittest discover -s tests -v
```
Run this after activating `.venv`. On Windows, you can invoke its interpreter directly without activation:
```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```
Tests cover unit state-machine validation, input normalization, policy & partner eligibility, idempotency replay & conflict detection, multi-threaded concurrency races, persistence across restarts, and full HTTP API integration.

---

## Canonical Seed Data

### Policies
| Policy ID | Holder | Status | Roadside Assistance | Result |
| :--- | :--- | :--- | :--- | :--- |
| `RSA-101` | Aarav Sharma | `ACTIVE` | Yes | Accepted (`201`) |
| `BASIC-202` | Meera Nair | `ACTIVE` | No | Rejected (`422 POLICY_NO_RSA_COVERAGE`) |
| `EXPIRED-303` | Rohan Kulkarni | `EXPIRED` | Yes | Rejected (`422 POLICY_INACTIVE`) |

### Service Partners
| Partner ID | Name | Supported Pincodes | Supported Services | Capacity |
| :--- | :--- | :--- | :--- | :--- |
| `P-01` | HSR Rapid Recovery | `560102`, `560103` | `Battery`, `Tyre`, `Towing` | `1` |
| `P-02` | Koramangala RoadCare Fleet | `560034`, `560095` | `Battery`, `Tyre`, `Lockout` | `2` |
| `P-03` | Bengaluru Heavy Tow Unit | `560102`, `560034` | `Towing` | `1` |

---

## Architecture Overview

The application follows a **single-process layered monolith** architecture so every business invariant executes within one ACID transaction boundary:

```
Browser UI (Customer Portal + Dispatcher Console)
       │  HTTP / JSON (/api/v1/*)
       ▼
API / Transport Layer (app/api/routes.py)
  • Request parsing, 64 KB payload cap, Pydantic v2 validation
  • Security headers, X-Request-ID, structured error envelopes
       │
       ▼
Service Layer (app/services/assist_service.py)
  • Transactional orchestration (BEGIN IMMEDIATE)
  • Policy eligibility, idempotency hashing, partner capacity check
  • State-machine enforcement & atomic audit trail writes
       │
   ┌───┴─────────────────────────┐
   ▼                             ▼
Domain Layer (app/domain/)   Repository Layer (app/repositories/)
  • Pure state machine         • Parameterized SQL queries
  • Pydantic models & errors   • Derived live partner capacity
                                 │
                                 ▼
                         SQLite 3 (WAL Mode)
```

### How Key Business Rules Are Guaranteed

1. **Policy Eligibility**: Verified inside `create_request()` against `policies`. Missing policy returns `404`, non-active returns `422 POLICY_INACTIVE`, and missing RSA coverage returns `422 POLICY_NO_RSA_COVERAGE`.
2. **Partner Eligibility & Derived Capacity**: Partner active load is computed directly from `assistance_requests` rows in active statuses (`ASSIGNED`, `EN_ROUTE`, `ARRIVED`). Because capacity is derived rather than stored in a separate mutable counter, completing or cancelling a request automatically frees capacity in the same commit and can never drift out of sync.
3. **Strict State Machine**: Enforced centrally in `app/domain/state_machine.py` (`OPEN → ASSIGNED → EN_ROUTE → ARRIVED → COMPLETED`, plus `OPEN/ASSIGNED → CANCELLED`). Direct `PATCH /status` to `ASSIGNED` is rejected (`409 ASSIGNMENT_REQUIRED`) so partner eligibility can never be bypassed. Terminal statuses (`COMPLETED`, `CANCELLED`) are immutable (`409 TERMINAL_STATE_IMMUTABLE`).
4. **Idempotency**: `POST /api/v1/requests` accepts an `Idempotency-Key` header. The canonical normalized payload is hashed with SHA-256 and stored in `idempotency_keys` within the same `BEGIN IMMEDIATE` transaction as request creation. Identical replays return `200 OK` + `X-Idempotent-Replay: true`; different payloads with the same key return `409 IDEMPOTENCY_CONFLICT`.
5. **Concurrency Safety**: SQLite connections run with `isolation_level=None`, `journal_mode=WAL`, and `busy_timeout=15000`, using explicit `BEGIN IMMEDIATE` write locks with retry-on-busy. Concurrent dispatchers targeting a partner with limited capacity serialize cleanly—strictly respecting `partner.capacity` without over-allocation.
6. **Auditability**: Every creation (`NULL → OPEN`) and status transition writes an append-only row in `request_status_history` containing `previous_status`, `new_status`, `changed_by`, `note`, and ISO-8601 UTC `changed_at` inside the same database transaction.

---

## Project Layout

```
acko-roadside-assist/
├── run.py                                  # Local WSGI server & CLI
├── requirements.txt                        # Runtime dependencies (pydantic, Werkzeug)
├── .env.example                            # Configuration reference
├── README.md                               # Setup & overview
├── app/
│   ├── config.py                           # Environment configuration
│   ├── database.py                         # SQLite WAL + BEGIN IMMEDIATE wrapper
│   ├── seed.py                             # Canonical seed & demo reset helpers
│   ├── wsgi.py                             # WSGI entrypoint (gunicorn/waitress compatible)
│   ├── domain/
│   │   ├── errors.py                       # Typed domain/HTTP exceptions
│   │   ├── models.py                       # Enums & Pydantic v2 input schemas
│   │   └── state_machine.py                # Deterministic transition validator
│   ├── repositories/
│   │   └── assist_repository.py            # Parameterized SQL data access
│   ├── services/
│   │   └── assist_service.py               # Transactional business logic
│   ├── api/
│   │   └── routes.py                       # REST endpoints & static UI serving
│   └── static/
│       ├── index.html                      # Customer & Dispatcher UI shell
│       ├── styles.css                      # Clean responsive operational styles
│       └── app.js                          # Vanilla ES6 API client & state UI
├── docs/
│   ├── ARCHITECTURE.md                     # Deep architectural & scaling notes
│   ├── API_CONTRACT.md                     # Complete REST API reference & curl examples
│   ├── DATA_MODEL.md                       # Relational schema, constraints & indexes
│   └── DECISIONS.md                        # Key engineering trade-offs
└── tests/
    ├── test_state_machine.py               # Unit tests for transition rules
    ├── test_validation.py                  # Unit tests for input validation
    ├── test_api_and_business_rules.py      # End-to-end API & domain integration tests
    └── test_concurrency_and_idempotency.py # Multi-threaded race & idempotency tests
```

Further documentation:
- [Architecture Deep-Dive](docs/ARCHITECTURE.md)
- [REST API Contract](docs/API_CONTRACT.md)
- [Relational Data Model](docs/DATA_MODEL.md)
- [Architectural Decisions & Trade-Offs](docs/DECISIONS.md)
