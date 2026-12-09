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
    ensure_demo_analytics_data(db)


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
    ensure_demo_analytics_data(db)


# Deterministic synthetic analytics rows live in dedicated demo tables, never in dispatch records.
def ensure_demo_analytics_data(db: Database, *, days: int = 180) -> int:
    import math
    import random
    from datetime import date, timedelta

    today = date.today()
    start = today - timedelta(days=days - 1)
    pincodes = {"560102": 1.10, "560103": 0.88, "560034": 1.22, "560095": 0.76}
    issues = {"Battery": 2.5, "Tyre": 1.9, "Towing": 0.85, "Lockout": 0.72}
    with db.read_connection() as conn:
        existing = conn.execute(text("SELECT COUNT(*), MAX(day) FROM analytics_demo_daily")).one()
    if int(existing[0] or 0) >= days * len(pincodes) * len(issues) and existing[1] >= today:
        return 0
    partners = [
        ("P-01", "HSR Rapid Recovery", 1, 0.62),
        ("P-02", "Koramangala RoadCare Fleet", 2, 0.71),
        ("P-03", "Bengaluru Heavy Tow Unit", 1, 0.48),
    ]
    demand_rows, partner_rows = [], []
    for offset in range(days):
        day = start + timedelta(days=offset)
        rng = random.Random(20261209 + day.toordinal())
        weekday = 1.12 if day.weekday() >= 5 else 1.0
        season = 1 + 0.13 * math.sin(offset / 13) + 0.07 * math.sin(offset / 31)
        for pin, pin_factor in pincodes.items():
            for issue, issue_factor in issues.items():
                expected = pin_factor * issue_factor * weekday * season
                count = max(0, round(rng.gauss(expected, max(0.55, math.sqrt(expected) * 0.62))))
                completed = min(count, round(count * min(0.96, max(0.72, rng.gauss(0.87, 0.035)))))
                cancelled = min(count - completed, round(count * min(0.12, max(0.02, rng.gauss(0.055, 0.012)))))
                demand_rows.append({
                    "day": day, "pincode": pin, "issue_type": issue, "request_count": count,
                    "completed": completed, "cancelled": cancelled, "active": count - completed - cancelled,
                    "average_response_seconds": round(rng.uniform(480, 2040), 2),
                    "average_completion_seconds": round(rng.uniform(2280, 6720), 2),
                })
        for partner_id, name, capacity, base in partners:
            utilisation = min(96, max(12, base * 100 + rng.gauss(0, 12) + 5 * math.sin(offset / 9)))
            attributed = max(0, round(rng.gauss(3.2 * base, 1.15)))
            partner_rows.append({
                "day": day, "partner_id": partner_id, "partner_name": name, "capacity": capacity,
                "active_assignments": min(capacity, max(0, round(capacity * utilisation / 100))),
                "attributed_requests": attributed,
                "completed_requests": min(attributed, round(attributed * rng.uniform(0.78, 0.96))),
                "utilisation_percent": round(utilisation, 2),
            })
    with db.write_transaction() as conn:
        conn.execute(text("""
            INSERT INTO analytics_demo_daily
              (day,pincode,issue_type,request_count,completed,cancelled,active,average_response_seconds,average_completion_seconds)
            VALUES (:day,:pincode,:issue_type,:request_count,:completed,:cancelled,:active,:average_response_seconds,:average_completion_seconds)
            ON CONFLICT (day,pincode,issue_type) DO NOTHING
        """), demand_rows)
        conn.execute(text("""
            INSERT INTO analytics_demo_partner_daily
              (day,partner_id,partner_name,capacity,active_assignments,attributed_requests,completed_requests,utilisation_percent)
            VALUES (:day,:partner_id,:partner_name,:capacity,:active_assignments,:attributed_requests,:completed_requests,:utilisation_percent)
            ON CONFLICT (day,partner_id) DO NOTHING
        """), partner_rows)
    return len(demand_rows) + len(partner_rows)



if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    settings = Settings.from_env()
    db = Database(settings.database_url)
    ensure_seed_data(db)
    logger.info("Canonical seed policies and service partners ensured in PostgreSQL.")
    db.close()
