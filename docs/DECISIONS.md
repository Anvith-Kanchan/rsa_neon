# Architectural Decisions & Trade-Offs

| # | Decision | Rationale | Alternative Considered & Rejected |
| :--- | :--- | :--- | :--- |
| 1 | **Single layered monolith (`Werkzeug` + `Pydantic v2` + `SQLite`)** | Keeps all invariants (idempotency, policy checks, capacity checks, audit trail) inside one ACID transaction with minimal setup friction and zero build toolchain requirements. | Microservices (unnecessary distributed transaction complexity) or heavy ORM stack. |
| 2 | **Derived partner capacity via active-status query** | Eliminates counter drift permanently; moving a request to `COMPLETED` or `CANCELLED` releases capacity atomically in the same commit. | Storing mutable `available_capacity` column (prone to drift if any transition forgets to increment/decrement). |
| 3 | **SQLite `isolation_level=None` + `BEGIN IMMEDIATE` + WAL** | Forces write lock acquisition *before* reads inside critical sections, guaranteeing strict serializability under concurrent partner assignments and duplicate idempotent retries. | Default Python `sqlite3` `DEFERRED` transactions (deadlocks with `OperationalError` on concurrent read-to-write upgrades). |
| 4 | **Idempotency keys recorded only on accepted requests** | Prevents a typo or rejected policy (`BASIC-202`) from permanently poisoning a client key; once a request is accepted, replays return `200 OK` and payload mutations return `409 IDEMPOTENCY_CONFLICT`. | Persisting failed/422 responses in `idempotency_keys`. |
| 5 | **Separate `/assign` endpoint vs generic `PATCH /status`** | Makes it impossible to transition `OPEN → ASSIGNED` without specifying and validating an eligible partner. | Allowing `PATCH /status` with optional `partner_id` (weaker contract and easier to misconfigure). |
| 6 | **Vanilla ES6 + CSS frontend served by backend** | Zero Node/npm dependency chain, fast load, single command (`python run.py`) launches full stack cleanly on any machine. | React + Vite SPA requiring separate build/dev servers. |
