#!/usr/bin/env python3
"""Safe, idempotent SQLite-to-PostgreSQL relational data migration utility."""
from __future__ import annotations

import argparse
import logging
import sqlite3
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.config import Settings

logger = logging.getLogger("acko.sqlite_migration")

TABLES_IN_ORDER = (
    "policies",
    "service_partners",
    "partner_pincodes",
    "partner_services",
    "assistance_requests",
    "request_status_history",
    "idempotency_keys",
)
SQLITE_SELECT_BY_TABLE = {
    "policies": "SELECT * FROM policies",
    "service_partners": "SELECT * FROM service_partners",
    "partner_pincodes": "SELECT * FROM partner_pincodes",
    "partner_services": "SELECT * FROM partner_services",
    "assistance_requests": "SELECT * FROM assistance_requests",
    "request_status_history": "SELECT * FROM request_status_history",
    "idempotency_keys": "SELECT * FROM idempotency_keys",
}
DESTINATION_COUNT_SQL_BY_TABLE = {
    "policies": "SELECT COUNT(*) FROM policies",
    "service_partners": "SELECT COUNT(*) FROM service_partners",
    "partner_pincodes": "SELECT COUNT(*) FROM partner_pincodes",
    "partner_services": "SELECT COUNT(*) FROM partner_services",
    "assistance_requests": "SELECT COUNT(*) FROM assistance_requests",
    "request_status_history": "SELECT COUNT(*) FROM request_status_history",
    "idempotency_keys": "SELECT COUNT(*) FROM idempotency_keys",
}


def parse_sqlite_timestamp(raw: str | None) -> datetime:
    if not raw:
        return datetime.now(timezone.utc)
    cleaned = raw.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def convert_sqlite_bool(raw: Any) -> bool:
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, int):
        return raw != 0
    if isinstance(raw, str):
        return raw.strip().lower() in {"1", "true", "yes"}
    return bool(raw)


@dataclass
class MigrationReport:
    mode: str
    source_counts: dict[str, int] = field(default_factory=dict)
    inserted_counts: dict[str, int] = field(default_factory=dict)
    skipped_duplicates: dict[str, int] = field(default_factory=dict)
    destination_counts: dict[str, int] = field(default_factory=dict)
    failed_records: list[dict[str, Any]] = field(default_factory=list)
    fk_violations: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.failed_records and not self.fk_violations


def read_sqlite_snapshot(sqlite_path: Path) -> dict[str, list[dict[str, Any]]]:
    if not sqlite_path.is_file():
        raise FileNotFoundError(f"SQLite source database not found: {sqlite_path}")
    conn = sqlite3.connect(str(sqlite_path))
    conn.row_factory = sqlite3.Row
    try:
        snapshot: dict[str, list[dict[str, Any]]] = {}
        existing_tables = {
            r["name"]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        for table in TABLES_IN_ORDER:
            if table not in existing_tables:
                snapshot[table] = []
                continue
            rows = conn.execute(SQLITE_SELECT_BY_TABLE[table]).fetchall()
            snapshot[table] = [dict(r) for r in rows]
        return snapshot
    finally:
        conn.close()


def validate_snapshot_referential_integrity(snapshot: dict[str, list[dict[str, Any]]]) -> list[str]:
    violations: list[str] = []
    policy_ids = {r["policy_id"] for r in snapshot["policies"]}
    partner_ids = {r["partner_id"] for r in snapshot["service_partners"]}
    request_ids = {r["request_id"] for r in snapshot["assistance_requests"]}

    for row in snapshot["partner_pincodes"]:
        if row["partner_id"] not in partner_ids:
            violations.append(f"partner_pincodes orphan partner_id={row['partner_id']}")
    for row in snapshot["partner_services"]:
        if row["partner_id"] not in partner_ids:
            violations.append(f"partner_services orphan partner_id={row['partner_id']}")
    for row in snapshot["assistance_requests"]:
        if row["policy_id"] not in policy_ids:
            violations.append(
                f"assistance_requests {row['request_id']} references missing policy_id={row['policy_id']}"
            )
        if row.get("assigned_partner_id") and row["assigned_partner_id"] not in partner_ids:
            violations.append(
                f"assistance_requests {row['request_id']} references missing partner_id={row['assigned_partner_id']}"
            )
    for row in snapshot["request_status_history"]:
        if row["request_id"] not in request_ids:
            violations.append(
                f"request_status_history id={row['id']} references missing request_id={row['request_id']}"
            )
    for row in snapshot["idempotency_keys"]:
        if row["request_id"] not in request_ids:
            violations.append(
                f"idempotency_keys key={row['idempotency_key']} references missing request_id={row['request_id']}"
            )
    return violations


def transform_row(table: str, row: dict[str, Any]) -> dict[str, Any]:
    if table == "policies":
        return {
            "policy_id": row["policy_id"],
            "holder_name": row["holder_name"],
            "status": row["status"],
            "has_rsa_coverage": convert_sqlite_bool(row["has_rsa_coverage"]),
            "created_at": parse_sqlite_timestamp(row.get("created_at")),
        }
    if table == "service_partners":
        return {
            "partner_id": row["partner_id"],
            "name": row["name"],
            "contact_phone": row["contact_phone"],
            "status": row.get("status", "ACTIVE"),
            "capacity": int(row["capacity"]),
            "created_at": parse_sqlite_timestamp(row.get("created_at")),
        }
    if table in {"partner_pincodes", "partner_services"}:
        return dict(row)
    if table == "assistance_requests":
        return {
            "request_id": row["request_id"],
            "policy_id": row["policy_id"],
            "vehicle_registration": row["vehicle_registration"],
            "contact_name": row["contact_name"],
            "contact_phone": row["contact_phone"],
            "issue_type": row["issue_type"],
            "pincode": str(row["pincode"]),
            "location_note": row.get("location_note") or "",
            "status": row["status"],
            "assigned_partner_id": row.get("assigned_partner_id"),
            "version": int(row.get("version", 1)),
            "created_at": parse_sqlite_timestamp(row.get("created_at")),
            "updated_at": parse_sqlite_timestamp(row.get("updated_at")),
        }
    if table == "request_status_history":
        return {
            "id": int(row["id"]),
            "request_id": row["request_id"],
            "previous_status": row.get("previous_status"),
            "new_status": row["new_status"],
            "changed_by": row["changed_by"],
            "note": row.get("note") or "",
            "changed_at": parse_sqlite_timestamp(row.get("changed_at")),
        }
    if table == "idempotency_keys":
        return {
            "idempotency_key": row["idempotency_key"],
            "request_hash": row["request_hash"],
            "request_id": row["request_id"],
            "created_at": parse_sqlite_timestamp(row.get("created_at")),
        }
    raise ValueError(f"Unsupported table: {table}")


INSERT_SQL_BY_TABLE: dict[str, str] = {
    "policies": """
        INSERT INTO policies (policy_id, holder_name, status, has_rsa_coverage, created_at)
        VALUES (:policy_id, :holder_name, :status, :has_rsa_coverage, :created_at)
        ON CONFLICT (policy_id) DO NOTHING
    """,
    "service_partners": """
        INSERT INTO service_partners (partner_id, name, contact_phone, status, capacity, created_at)
        VALUES (:partner_id, :name, :contact_phone, :status, :capacity, :created_at)
        ON CONFLICT (partner_id) DO NOTHING
    """,
    "partner_pincodes": """
        INSERT INTO partner_pincodes (partner_id, pincode)
        VALUES (:partner_id, :pincode)
        ON CONFLICT (partner_id, pincode) DO NOTHING
    """,
    "partner_services": """
        INSERT INTO partner_services (partner_id, service_type)
        VALUES (:partner_id, :service_type)
        ON CONFLICT (partner_id, service_type) DO NOTHING
    """,
    "assistance_requests": """
        INSERT INTO assistance_requests (
            request_id, policy_id, vehicle_registration, contact_name, contact_phone,
            issue_type, pincode, location_note, status, assigned_partner_id,
            version, created_at, updated_at
        ) VALUES (
            :request_id, :policy_id, :vehicle_registration, :contact_name, :contact_phone,
            :issue_type, :pincode, :location_note, :status, :assigned_partner_id,
            :version, :created_at, :updated_at
        )
        ON CONFLICT (request_id) DO NOTHING
    """,
    "request_status_history": """
        INSERT INTO request_status_history (
            id, request_id, previous_status, new_status, changed_by, note, changed_at
        ) VALUES (
            :id, :request_id, :previous_status, :new_status, :changed_by, :note, :changed_at
        )
        ON CONFLICT (id) DO NOTHING
    """,
    "idempotency_keys": """
        INSERT INTO idempotency_keys (idempotency_key, request_hash, request_id, created_at)
        VALUES (:idempotency_key, :request_hash, :request_id, :created_at)
        ON CONFLICT (idempotency_key) DO NOTHING
    """,
}


def migrate_sqlite_to_postgres(
    *,
    sqlite_path: Path,
    database_url: str | None = None,
    apply: bool = False,
    batch_size: int = 200,
) -> MigrationReport:
    report = MigrationReport(mode="apply" if apply else "dry-run")
    snapshot = read_sqlite_snapshot(sqlite_path)
    for table in TABLES_IN_ORDER:
        report.source_counts[table] = len(snapshot[table])

    report.fk_violations = validate_snapshot_referential_integrity(snapshot)

    transformed: dict[str, list[dict[str, Any]]] = {t: [] for t in TABLES_IN_ORDER}
    for table in TABLES_IN_ORDER:
        for idx, raw_row in enumerate(snapshot[table]):
            try:
                transformed[table].append(transform_row(table, raw_row))
            except Exception as exc:
                report.failed_records.append({"table": table, "row_index": idx, "error": str(exc)})

    if not apply or not report.ok:
        return report

    from sqlalchemy import text
    from app.database import Database

    settings = Settings.from_env(database_url_override=database_url)
    db = Database(settings.database_url)
    try:
        with db.write_transaction() as conn:
            for table in TABLES_IN_ORDER:
                rows = transformed[table]
                inserted = 0
                skipped = 0
                stmt = text(INSERT_SQL_BY_TABLE[table])
                for start in range(0, len(rows), batch_size):
                    for item in rows[start : start + batch_size]:
                        try:
                            with conn.begin_nested():
                                res = conn.execute(stmt, item)
                                if (res.rowcount or 0) > 0:
                                    inserted += 1
                                else:
                                    skipped += 1
                        except Exception as exc:
                            report.failed_records.append(
                                {"table": table, "record": str(item.get("request_id") or item.get("id")), "error": str(exc)}
                            )
                report.inserted_counts[table] = inserted
                report.skipped_duplicates[table] = skipped

            conn.execute(
                text(
                    """
                    SELECT setval(
                        pg_get_serial_sequence('request_status_history', 'id'),
                        COALESCE((SELECT MAX(id) FROM request_status_history), 1),
                        true
                    )
                    """
                )
            )
            for table in TABLES_IN_ORDER:
                cnt = conn.execute(text(DESTINATION_COUNT_SQL_BY_TABLE[table])).scalar()
                report.destination_counts[table] = int(cnt or 0)
    finally:
        db.close()

    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Migrate RSA Neon SQLite data into PostgreSQL.")
    parser.add_argument("--sqlite-path", required=True, help="Path to source SQLite .db file")
    parser.add_argument("--database-url", default=None, help="Destination PostgreSQL URL")
    parser.add_argument("--batch-size", type=int, default=200, help="Batch size for chunked inserts")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Validate without writing (default)")
    mode.add_argument("--apply", action="store_true", help="Execute idempotent import into PostgreSQL")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    report = migrate_sqlite_to_postgres(
        sqlite_path=Path(args.sqlite_path),
        database_url=args.database_url,
        apply=bool(args.apply),
        batch_size=args.batch_size,
    )

    print(f"=== SQLite -> PostgreSQL Migration Report ({report.mode}) ===")
    for table in TABLES_IN_ORDER:
        src = report.source_counts.get(table, 0)
        if args.apply:
            ins = report.inserted_counts.get(table, 0)
            dup = report.skipped_duplicates.get(table, 0)
            dst = report.destination_counts.get(table, 0)
            print(f"  {table:24s} source={src:4d} inserted={ins:4d} skipped_dup={dup:4d} dest_total={dst:4d}")
        else:
            print(f"  {table:24s} source={src:4d} (validated for import)")

    if report.fk_violations:
        print("Foreign-key consistency errors:", report.fk_violations)
    if report.failed_records:
        print("Failed records:", report.failed_records)
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
