from __future__ import annotations

import logging
from sqlalchemy import text
from sqlalchemy.engine import Connection

from app.config import Settings
from app.database import Database, utc_now

logger = logging.getLogger("acko.seed")

SEED_POLICIES = [
    {"policy_id": "RSA-101", "holder_name": "Aarav Sharma", "status": "ACTIVE", "has_rsa_coverage": True},
    {"policy_id": "BASIC-202", "holder_name": "Meera Nair", "status": "ACTIVE", "has_rsa_coverage": False},
    {"policy_id": "EXPIRED-303", "holder_name": "Rohan Kulkarni", "status": "EXPIRED", "has_rsa_coverage": True},
]

SEED_PARTNERS = [
    {
        "partner_id": "P-01",
        "name": "HSR Rapid Recovery",
        "contact_phone": "+91-8041001101",
        "status": "ACTIVE",
        "capacity": 1,
        "pincodes": ["560102", "560103"],
        "services": ["Battery", "Tyre", "Towing"],
    },
    {
        "partner_id": "P-02",
        "name": "Koramangala RoadCare Fleet",
        "contact_phone": "+91-8041001102",
        "status": "ACTIVE",
        "capacity": 2,
        "pincodes": ["560034", "560095"],
        "services": ["Battery", "Tyre", "Lockout"],
    },
    {
        "partner_id": "P-03",
        "name": "Bengaluru Heavy Tow Unit",
        "contact_phone": "+91-8041001103",
        "status": "ACTIVE",
        "capacity": 1,
        "pincodes": ["560102", "560034"],
        "services": ["Towing"],
    },
]


def _upsert_seed_records(conn: Connection) -> None:
    now = utc_now()
    for policy in SEED_POLICIES:
        conn.execute(
            text(
                """
                INSERT INTO policies (policy_id, holder_name, status, has_rsa_coverage, created_at)
                VALUES (:policy_id, :holder_name, :status, :has_rsa_coverage, :created_at)
                ON CONFLICT (policy_id) DO NOTHING
                """
            ),
            {**policy, "created_at": now},
        )
    for partner in SEED_PARTNERS:
        conn.execute(
            text(
                """
                INSERT INTO service_partners (partner_id, name, contact_phone, status, capacity, created_at)
                VALUES (:partner_id, :name, :contact_phone, :status, :capacity, :created_at)
                ON CONFLICT (partner_id) DO NOTHING
                """
            ),
            {
                "partner_id": partner["partner_id"],
                "name": partner["name"],
                "contact_phone": partner["contact_phone"],
                "status": partner["status"],
                "capacity": partner["capacity"],
                "created_at": now,
            },
        )
        for pincode in partner["pincodes"]:
            conn.execute(
                text(
                    "INSERT INTO partner_pincodes (partner_id, pincode) VALUES (:partner_id, :pincode) ON CONFLICT DO NOTHING"
                ),
                {"partner_id": partner["partner_id"], "pincode": pincode},
            )
        for service in partner["services"]:
            conn.execute(
                text(
                    "INSERT INTO partner_services (partner_id, service_type) VALUES (:partner_id, :service_type) ON CONFLICT DO NOTHING"
                ),
                {"partner_id": partner["partner_id"], "service_type": service},
            )


def ensure_seed_data(db: Database) -> None:
    with db.write_transaction() as conn:
        _upsert_seed_records(conn)


def reset_to_seed_data(db: Database, *, clear_knowledge_incidents: bool = True) -> None:
    with db.write_transaction() as conn:
        conn.execute(text("DELETE FROM idempotency_keys"))
        conn.execute(text("DELETE FROM request_status_history"))
        conn.execute(text("DELETE FROM event_outbox"))
        conn.execute(text("DELETE FROM processed_events"))
        if clear_knowledge_incidents:
            conn.execute(text("DELETE FROM knowledge_chunks WHERE source_type = 'INCIDENT'"))
        conn.execute(text("DELETE FROM assistance_requests"))
        conn.execute(text("DELETE FROM partner_pincodes"))
        conn.execute(text("DELETE FROM partner_services"))
        conn.execute(text("DELETE FROM service_partners"))
        conn.execute(text("DELETE FROM policies"))
        _upsert_seed_records(conn)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    settings = Settings.from_env()
    db = Database(settings.database_url)
    ensure_seed_data(db)
    logger.info("Canonical seed policies and service partners ensured in PostgreSQL.")
    db.close()
