from __future__ import annotations

import random
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS policies (
    policy_id TEXT PRIMARY KEY,
    holder_name TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('ACTIVE', 'EXPIRED', 'CANCELLED')),
    has_rsa_coverage INTEGER NOT NULL CHECK (has_rsa_coverage IN (0, 1)),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS service_partners (
    partner_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    contact_phone TEXT NOT NULL,
    capacity INTEGER NOT NULL CHECK (capacity >= 1),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS partner_pincodes (
    partner_id TEXT NOT NULL,
    pincode TEXT NOT NULL,
    PRIMARY KEY (partner_id, pincode),
    FOREIGN KEY (partner_id) REFERENCES service_partners(partner_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_partner_pincodes_pincode
    ON partner_pincodes(pincode, partner_id);

CREATE TABLE IF NOT EXISTS partner_services (
    partner_id TEXT NOT NULL,
    service_type TEXT NOT NULL CHECK (service_type IN ('Battery', 'Tyre', 'Towing', 'Lockout')),
    PRIMARY KEY (partner_id, service_type),
    FOREIGN KEY (partner_id) REFERENCES service_partners(partner_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_partner_services_type
    ON partner_services(service_type, partner_id);

CREATE TABLE IF NOT EXISTS assistance_requests (
    request_id TEXT PRIMARY KEY,
    policy_id TEXT NOT NULL,
    vehicle_registration TEXT NOT NULL,
    contact_name TEXT NOT NULL,
    contact_phone TEXT NOT NULL,
    issue_type TEXT NOT NULL CHECK (issue_type IN ('Battery', 'Tyre', 'Towing', 'Lockout')),
    pincode TEXT NOT NULL,
    location_note TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL CHECK (
        status IN ('OPEN', 'ASSIGNED', 'EN_ROUTE', 'ARRIVED', 'COMPLETED', 'CANCELLED')
    ),
    assigned_partner_id TEXT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (policy_id) REFERENCES policies(policy_id),
    FOREIGN KEY (assigned_partner_id) REFERENCES service_partners(partner_id)
);

CREATE INDEX IF NOT EXISTS idx_requests_policy_created
    ON assistance_requests(policy_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_requests_status_created
    ON assistance_requests(status, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_requests_partner_status
    ON assistance_requests(assigned_partner_id, status);

CREATE TABLE IF NOT EXISTS request_status_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id TEXT NOT NULL,
    previous_status TEXT NULL CHECK (
        previous_status IS NULL OR previous_status IN (
            'OPEN', 'ASSIGNED', 'EN_ROUTE', 'ARRIVED', 'COMPLETED', 'CANCELLED'
        )
    ),
    new_status TEXT NOT NULL CHECK (
        new_status IN ('OPEN', 'ASSIGNED', 'EN_ROUTE', 'ARRIVED', 'COMPLETED', 'CANCELLED')
    ),
    changed_by TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    changed_at TEXT NOT NULL,
    FOREIGN KEY (request_id) REFERENCES assistance_requests(request_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_history_request_id
    ON request_status_history(request_id, id ASC);

CREATE TABLE IF NOT EXISTS idempotency_keys (
    idempotency_key TEXT PRIMARY KEY,
    request_hash TEXT NOT NULL,
    request_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (request_id) REFERENCES assistance_requests(request_id) ON DELETE CASCADE
);
"""


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class Database:
    """SQLite persistence wrapper using WAL mode and explicit BEGIN IMMEDIATE transactions."""

    def __init__(self, db_path: str) -> None:
        self.db_path = db_path
        path = Path(db_path)
        if db_path != ":memory:":
            path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def connect(self) -> sqlite3.Connection:
        # isolation_level=None disables implicit DEFERRED transactions so our explicit
        # BEGIN IMMEDIATE write locks serialize cleanly under concurrent load.
        conn = sqlite3.connect(
            self.db_path,
            timeout=15.0,
            isolation_level=None,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA busy_timeout = 15000;")
        if self.db_path != ":memory:":
            conn.execute("PRAGMA journal_mode = WAL;")
            conn.execute("PRAGMA synchronous = NORMAL;")
        return conn

    def _init_schema(self) -> None:
        conn = self.connect()
        try:
            conn.executescript(SCHEMA_SQL)
        finally:
            conn.close()

    @contextmanager
    def read_connection(self) -> Iterator[sqlite3.Connection]:
        conn = self.connect()
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def write_transaction(self, *, max_retries: int = 8) -> Iterator[sqlite3.Connection]:
        conn = self.connect()
        started = False
        try:
            for attempt in range(max_retries):
                try:
                    conn.execute("BEGIN IMMEDIATE;")
                    started = True
                    break
                except sqlite3.OperationalError as exc:
                    msg = str(exc).lower()
                    if ("locked" in msg or "busy" in msg) and attempt < max_retries - 1:
                        time.sleep(0.015 * (attempt + 1) + random.uniform(0.0, 0.015))
                        continue
                    raise
            yield conn
            conn.execute("COMMIT;")
            started = False
        except BaseException:
            if started:
                try:
                    conn.execute("ROLLBACK;")
                except sqlite3.Error:
                    pass
            raise
        finally:
            conn.close()

    def ping(self) -> bool:
        with self.read_connection() as conn:
            row = conn.execute("SELECT 1 AS ok;").fetchone()
            return bool(row and row["ok"] == 1)
