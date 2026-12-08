from __future__ import annotations

import sqlite3
from typing import Any

from app.domain.models import ACTIVE_PARTNER_STATUSES
from app.domain.state_machine import allowed_next_statuses


class AssistRepository:
    """SQL repository for policies, service partners, requests, audit history, and idempotency."""

    # --- Policies ---

    def list_policies(self, conn: sqlite3.Connection) -> list[dict[str, Any]]:
        rows = conn.execute(
            """
            SELECT policy_id, holder_name, status, has_rsa_coverage, created_at
            FROM policies
            ORDER BY policy_id ASC;
            """
        ).fetchall()
        return [self._serialize_policy(row) for row in rows]

    def get_policy(self, conn: sqlite3.Connection, policy_id: str) -> dict[str, Any] | None:
        row = conn.execute(
            """
            SELECT policy_id, holder_name, status, has_rsa_coverage, created_at
            FROM policies
            WHERE policy_id = ?;
            """,
            (policy_id,),
        ).fetchone()
        return self._serialize_policy(row) if row else None

    @staticmethod
    def _serialize_policy(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "policy_id": row["policy_id"],
            "holder_name": row["holder_name"],
            "status": row["status"],
            "has_rsa_coverage": bool(row["has_rsa_coverage"]),
            "eligible_for_rsa": row["status"] == "ACTIVE" and bool(row["has_rsa_coverage"]),
            "created_at": row["created_at"],
        }

    # --- Service Partners ---

    def list_partners(self, conn: sqlite3.Connection) -> list[dict[str, Any]]:
        partner_rows = conn.execute(
            """
            SELECT partner_id, name, contact_phone, capacity, created_at
            FROM service_partners
            ORDER BY partner_id ASC;
            """
        ).fetchall()
        return [self._hydrate_partner(conn, row) for row in partner_rows]

    def get_partner(self, conn: sqlite3.Connection, partner_id: str) -> dict[str, Any] | None:
        row = conn.execute(
            """
            SELECT partner_id, name, contact_phone, capacity, created_at
            FROM service_partners
            WHERE partner_id = ?;
            """,
            (partner_id,),
        ).fetchone()
        return self._hydrate_partner(conn, row) if row else None

    def count_partner_active_assignments(self, conn: sqlite3.Connection, partner_id: str) -> int:
        placeholders = ",".join("?" for _ in ACTIVE_PARTNER_STATUSES)
        row = conn.execute(
            f"""
            SELECT COUNT(*) AS cnt
            FROM assistance_requests
            WHERE assigned_partner_id = ?
              AND status IN ({placeholders});
            """,
            (partner_id, *ACTIVE_PARTNER_STATUSES),
        ).fetchone()
        return int(row["cnt"]) if row else 0

    def _hydrate_partner(self, conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
        pid = row["partner_id"]
        pincodes = [
            r["pincode"]
            for r in conn.execute(
                "SELECT pincode FROM partner_pincodes WHERE partner_id = ? ORDER BY pincode ASC;",
                (pid,),
            ).fetchall()
        ]
        services = [
            r["service_type"]
            for r in conn.execute(
                "SELECT service_type FROM partner_services WHERE partner_id = ? ORDER BY service_type ASC;",
                (pid,),
            ).fetchall()
        ]
        active_assignments = self.count_partner_active_assignments(conn, pid)
        capacity = int(row["capacity"])
        available_capacity = max(0, capacity - active_assignments)
        return {
            "partner_id": pid,
            "name": row["name"],
            "contact_phone": row["contact_phone"],
            "supported_pincodes": pincodes,
            "supported_services": services,
            "capacity": capacity,
            "active_assignments": active_assignments,
            "available_capacity": available_capacity,
            "created_at": row["created_at"],
        }

    # --- Idempotency ---

    def get_idempotency_record(
        self, conn: sqlite3.Connection, idempotency_key: str
    ) -> dict[str, Any] | None:
        row = conn.execute(
            """
            SELECT idempotency_key, request_hash, request_id, created_at
            FROM idempotency_keys
            WHERE idempotency_key = ?;
            """,
            (idempotency_key,),
        ).fetchone()
        return dict(row) if row else None

    def insert_idempotency_record(
        self,
        conn: sqlite3.Connection,
        *,
        idempotency_key: str,
        request_hash: str,
        request_id: str,
        created_at: str,
    ) -> None:
        conn.execute(
            """
            INSERT INTO idempotency_keys (idempotency_key, request_hash, request_id, created_at)
            VALUES (?, ?, ?, ?);
            """,
            (idempotency_key, request_hash, request_id, created_at),
        )

    # --- Assistance Requests ---

    def insert_request(self, conn: sqlite3.Connection, record: dict[str, Any]) -> None:
        conn.execute(
            """
            INSERT INTO assistance_requests (
                request_id, policy_id, vehicle_registration, contact_name, contact_phone,
                issue_type, pincode, location_note, status, assigned_partner_id,
                version, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                record["request_id"],
                record["policy_id"],
                record["vehicle_registration"],
                record["contact_name"],
                record["contact_phone"],
                record["issue_type"],
                record["pincode"],
                record["location_note"],
                record["status"],
                record["assigned_partner_id"],
                record["version"],
                record["created_at"],
                record["updated_at"],
            ),
        )

    def insert_status_history(
        self,
        conn: sqlite3.Connection,
        *,
        request_id: str,
        previous_status: str | None,
        new_status: str,
        changed_by: str,
        note: str,
        changed_at: str,
    ) -> None:
        conn.execute(
            """
            INSERT INTO request_status_history (
                request_id, previous_status, new_status, changed_by, note, changed_at
            ) VALUES (?, ?, ?, ?, ?, ?);
            """,
            (request_id, previous_status, new_status, changed_by, note, changed_at),
        )

    def get_request(
        self, conn: sqlite3.Connection, request_id: str, *, include_history: bool = True
    ) -> dict[str, Any] | None:
        row = conn.execute(
            """
            SELECT
                r.request_id, r.policy_id, r.vehicle_registration, r.contact_name,
                r.contact_phone, r.issue_type, r.pincode, r.location_note,
                r.status, r.assigned_partner_id, r.version, r.created_at, r.updated_at,
                p.holder_name AS policy_holder_name,
                sp.name AS partner_name,
                sp.contact_phone AS partner_contact_phone
            FROM assistance_requests r
            JOIN policies p ON p.policy_id = r.policy_id
            LEFT JOIN service_partners sp ON sp.partner_id = r.assigned_partner_id
            WHERE r.request_id = ?;
            """,
            (request_id,),
        ).fetchone()
        if not row:
            return None
        return self._serialize_request(conn, row, include_history=include_history)

    def list_requests(
        self,
        conn: sqlite3.Connection,
        *,
        policy_id: str | None = None,
        status: str | None = None,
        pincode: str | None = None,
        issue_type: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if policy_id:
            clauses.append("r.policy_id = ?")
            params.append(policy_id)
        if status:
            clauses.append("r.status = ?")
            params.append(status)
        if pincode:
            clauses.append("r.pincode = ?")
            params.append(pincode)
        if issue_type:
            clauses.append("r.issue_type = ?")
            params.append(issue_type)

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = conn.execute(
            f"""
            SELECT
                r.request_id, r.policy_id, r.vehicle_registration, r.contact_name,
                r.contact_phone, r.issue_type, r.pincode, r.location_note,
                r.status, r.assigned_partner_id, r.version, r.created_at, r.updated_at,
                p.holder_name AS policy_holder_name,
                sp.name AS partner_name,
                sp.contact_phone AS partner_contact_phone
            FROM assistance_requests r
            JOIN policies p ON p.policy_id = r.policy_id
            LEFT JOIN service_partners sp ON sp.partner_id = r.assigned_partner_id
            {where_sql}
            ORDER BY r.created_at DESC, r.request_id DESC;
            """,
            tuple(params),
        ).fetchall()
        return [self._serialize_request(conn, row, include_history=False) for row in rows]

    def get_status_history(self, conn: sqlite3.Connection, request_id: str) -> list[dict[str, Any]]:
        rows = conn.execute(
            """
            SELECT id, request_id, previous_status, new_status, changed_by, note, changed_at
            FROM request_status_history
            WHERE request_id = ?
            ORDER BY id ASC;
            """,
            (request_id,),
        ).fetchall()
        return [
            {
                "id": int(r["id"]),
                "request_id": r["request_id"],
                "previous_status": r["previous_status"],
                "new_status": r["new_status"],
                "changed_by": r["changed_by"],
                "note": r["note"],
                "changed_at": r["changed_at"],
            }
            for r in rows
        ]

    def assign_partner(
        self,
        conn: sqlite3.Connection,
        *,
        request_id: str,
        partner_id: str,
        updated_at: str,
    ) -> None:
        conn.execute(
            """
            UPDATE assistance_requests
            SET status = 'ASSIGNED',
                assigned_partner_id = ?,
                version = version + 1,
                updated_at = ?
            WHERE request_id = ?;
            """,
            (partner_id, updated_at, request_id),
        )

    def update_status(
        self,
        conn: sqlite3.Connection,
        *,
        request_id: str,
        new_status: str,
        updated_at: str,
    ) -> None:
        conn.execute(
            """
            UPDATE assistance_requests
            SET status = ?,
                version = version + 1,
                updated_at = ?
            WHERE request_id = ?;
            """,
            (new_status, updated_at, request_id),
        )

    def _serialize_request(
        self,
        conn: sqlite3.Connection,
        row: sqlite3.Row,
        *,
        include_history: bool,
    ) -> dict[str, Any]:
        assigned_partner = None
        if row["assigned_partner_id"]:
            assigned_partner = {
                "partner_id": row["assigned_partner_id"],
                "name": row["partner_name"],
                "contact_phone": row["partner_contact_phone"],
            }
        data: dict[str, Any] = {
            "request_id": row["request_id"],
            "policy_id": row["policy_id"],
            "policy_holder_name": row["policy_holder_name"],
            "vehicle_registration": row["vehicle_registration"],
            "contact_name": row["contact_name"],
            "contact_phone": row["contact_phone"],
            "issue_type": row["issue_type"],
            "pincode": row["pincode"],
            "location_note": row["location_note"],
            "status": row["status"],
            "assigned_partner_id": row["assigned_partner_id"],
            "assigned_partner": assigned_partner,
            "allowed_transitions": allowed_next_statuses(row["status"]),
            "version": int(row["version"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }
        if include_history:
            data["status_history"] = self.get_status_history(conn, row["request_id"])
        return data
