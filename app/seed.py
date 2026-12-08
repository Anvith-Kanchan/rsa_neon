from __future__ import annotations

import sqlite3
from app.database import Database, utc_now_iso

SEED_POLICIES = [
    {
        "policy_id": "RSA-101",
        "holder_name": "Aarav Sharma",
        "status": "ACTIVE",
        "has_rsa_coverage": 1,
    },
    {
        "policy_id": "BASIC-202",
        "holder_name": "Meera Nair",
        "status": "ACTIVE",
        "has_rsa_coverage": 0,
    },
    {
        "policy_id": "EXPIRED-303",
        "holder_name": "Rohan Kulkarni",
        "status": "EXPIRED",
        "has_rsa_coverage": 1,
    },
]

SEED_PARTNERS = [
    {
        "partner_id": "P-01",
        "name": "HSR Rapid Recovery",
        "contact_phone": "+91-8041001101",
        "capacity": 1,
        "pincodes": ["560102", "560103"],
        "services": ["Battery", "Tyre", "Towing"],
    },
    {
        "partner_id": "P-02",
        "name": "Koramangala RoadCare Fleet",
        "contact_phone": "+91-8041001102",
        "capacity": 2,
        "pincodes": ["560034", "560095"],
        "services": ["Battery", "Tyre", "Lockout"],
    },
    {
        "partner_id": "P-03",
        "name": "Bengaluru Heavy Tow Unit",
        "contact_phone": "+91-8041001103",
        "capacity": 1,
        "pincodes": ["560102", "560034"],
        "services": ["Towing"],
    },
]


def _upsert_seed_records(conn: sqlite3.Connection) -> None:
    now = utc_now_iso()
    for policy in SEED_POLICIES:
        conn.execute(
            """
            INSERT OR IGNORE INTO policies (
                policy_id, holder_name, status, has_rsa_coverage, created_at
            ) VALUES (?, ?, ?, ?, ?);
            """,
            (
                policy["policy_id"],
                policy["holder_name"],
                policy["status"],
                policy["has_rsa_coverage"],
                now,
            ),
        )

    for partner in SEED_PARTNERS:
        conn.execute(
            """
            INSERT OR IGNORE INTO service_partners (
                partner_id, name, contact_phone, capacity, created_at
            ) VALUES (?, ?, ?, ?, ?);
            """,
            (
                partner["partner_id"],
                partner["name"],
                partner["contact_phone"],
                partner["capacity"],
                now,
            ),
        )
        for pincode in partner["pincodes"]:
            conn.execute(
                """
                INSERT OR IGNORE INTO partner_pincodes (partner_id, pincode)
                VALUES (?, ?);
                """,
                (partner["partner_id"], pincode),
            )
        for service in partner["services"]:
            conn.execute(
                """
                INSERT OR IGNORE INTO partner_services (partner_id, service_type)
                VALUES (?, ?);
                """,
                (partner["partner_id"], service),
            )


def ensure_seed_data(db: Database) -> None:
    """Idempotently ensures the mandatory seed policies and partners exist."""
    with db.write_transaction() as conn:
        _upsert_seed_records(conn)


def reset_to_seed_data(db: Database) -> None:
    """Clears transactional and master tables and restores the canonical seed dataset."""
    with db.write_transaction() as conn:
        conn.execute("DELETE FROM idempotency_keys;")
        conn.execute("DELETE FROM request_status_history;")
        conn.execute("DELETE FROM assistance_requests;")
        conn.execute("DELETE FROM partner_pincodes;")
        conn.execute("DELETE FROM partner_services;")
        conn.execute("DELETE FROM service_partners;")
        conn.execute("DELETE FROM policies;")
        _upsert_seed_records(conn)
