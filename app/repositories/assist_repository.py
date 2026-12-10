from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection

from app.domain.models import ACTIVE_PARTNER_STATUSES
from app.domain.state_machine import allowed_next_statuses
from app.infrastructure.postgres.connection import to_iso_z


class AssistRepository:
    """PostgreSQL SQLAlchemy Core repository with explicit row-level and advisory locking."""

    def acquire_idempotency_lock(self, conn: Connection, idempotency_key: str) -> None:
        conn.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": idempotency_key},
        )

    def lock_request_for_update(self, conn: Connection, request_id: str) -> dict[str, Any] | None:
        row = conn.execute(
            text(
                """
                SELECT
                    request_id, policy_id, vehicle_registration, contact_name,
                    contact_phone, issue_type, pincode, location_note,
                    status, assigned_partner_id, version, created_at, updated_at
                FROM assistance_requests
                WHERE request_id = :request_id
                FOR UPDATE
                """
            ),
            {"request_id": request_id},
        ).mappings().first()
        return dict(row) if row else None

    def lock_partner_for_update(self, conn: Connection, partner_id: str) -> dict[str, Any] | None:
        # A transaction-scoped advisory lock serializes assignments for this partner
        # without granting the API UPDATE privilege on service_partners. Hash
        # collisions only serialize unrelated partners; they cannot weaken capacity safety.
        conn.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:partner_id, 0))"),
            {"partner_id": partner_id},
        )
        row = conn.execute(
            text(
                """
                SELECT partner_id, name, contact_phone, status, capacity, created_at
                FROM service_partners
                WHERE partner_id = :partner_id
                """
            ),
            {"partner_id": partner_id},
        ).mappings().first()
        if not row:
            return None
        return self._hydrate_partner_from_row(conn, dict(row))

    def list_policies(self, conn: Connection) -> list[dict[str, Any]]:
        rows = conn.execute(
            text(
                """
                SELECT policy_id, holder_name, status, has_rsa_coverage, created_at
                FROM policies
                ORDER BY policy_id ASC
                """
            )
        ).mappings().all()
        return [self._serialize_policy(dict(row)) for row in rows]

    def get_policy(self, conn: Connection, policy_id: str) -> dict[str, Any] | None:
        row = conn.execute(
            text(
                """
                SELECT policy_id, holder_name, status, has_rsa_coverage, created_at
                FROM policies
                WHERE policy_id = :policy_id
                """
            ),
            {"policy_id": policy_id},
        ).mappings().first()
        return self._serialize_policy(dict(row)) if row else None

    @staticmethod
    def _serialize_policy(row: dict[str, Any]) -> dict[str, Any]:
        return {
            "policy_id": row["policy_id"],
            "holder_name": row["holder_name"],
            "status": row["status"],
            "has_rsa_coverage": bool(row["has_rsa_coverage"]),
            "eligible_for_rsa": row["status"] == "ACTIVE" and bool(row["has_rsa_coverage"]),
            "created_at": to_iso_z(row["created_at"]),
        }

    def list_partners(self, conn: Connection) -> list[dict[str, Any]]:
        rows = conn.execute(
            text(
                """
                SELECT
                    sp.partner_id,
                    sp.name,
                    sp.contact_phone,
                    sp.status,
                    sp.capacity,
                    sp.created_at,
                    COALESCE(
                        (
                            SELECT ARRAY_AGG(pp.pincode ORDER BY pp.pincode ASC)
                            FROM partner_pincodes pp
                            WHERE pp.partner_id = sp.partner_id
                        ),
                        ARRAY[]::varchar[]
                    ) AS supported_pincodes,
                    COALESCE(
                        (
                            SELECT ARRAY_AGG(ps.service_type ORDER BY ps.service_type ASC)
                            FROM partner_services ps
                            WHERE ps.partner_id = sp.partner_id
                        ),
                        ARRAY[]::text[]
                    ) AS supported_services,
                    (
                        SELECT COUNT(*)
                        FROM assistance_requests ar
                        WHERE ar.assigned_partner_id = sp.partner_id
                          AND ar.status = ANY(:active_statuses)
                    ) AS active_assignments
                FROM service_partners sp
                ORDER BY sp.partner_id ASC
                """
            ),
            {"active_statuses": list(ACTIVE_PARTNER_STATUSES)},
        ).mappings().all()

        partners: list[dict[str, Any]] = []
        for row in rows:
            capacity = int(row["capacity"])
            active = int(row["active_assignments"])
            partners.append(
                {
                    "partner_id": row["partner_id"],
                    "name": row["name"],
                    "contact_phone": row["contact_phone"],
                    "status": row["status"],
                    "supported_pincodes": list(row["supported_pincodes"] or []),
                    "supported_services": list(row["supported_services"] or []),
                    "capacity": capacity,
                    "active_assignments": active,
                    "available_capacity": max(0, capacity - active),
                    "created_at": to_iso_z(row["created_at"]),
                }
            )
        return partners

    def get_partner(self, conn: Connection, partner_id: str) -> dict[str, Any] | None:
        row = conn.execute(
            text(
                """
                SELECT partner_id, name, contact_phone, status, capacity, created_at
                FROM service_partners
                WHERE partner_id = :partner_id
                """
            ),
            {"partner_id": partner_id},
        ).mappings().first()
        return self._hydrate_partner_from_row(conn, dict(row)) if row else None

    def count_partner_active_assignments(self, conn: Connection, partner_id: str) -> int:
        count = conn.execute(
            text(
                """
                SELECT COUNT(*)
                FROM assistance_requests
                WHERE assigned_partner_id = :partner_id
                  AND status = ANY(:active_statuses)
                """
            ),
            {"partner_id": partner_id, "active_statuses": list(ACTIVE_PARTNER_STATUSES)},
        ).scalar()
        return int(count or 0)

    def _hydrate_partner_from_row(self, conn: Connection, row: dict[str, Any]) -> dict[str, Any]:
        pid = row["partner_id"]
        pincodes = list(
            conn.execute(
                text("SELECT pincode FROM partner_pincodes WHERE partner_id = :pid ORDER BY pincode ASC"),
                {"pid": pid},
            ).scalars().all()
        )
        services = list(
            conn.execute(
                text("SELECT service_type FROM partner_services WHERE partner_id = :pid ORDER BY service_type ASC"),
                {"pid": pid},
            ).scalars().all()
        )
        active = self.count_partner_active_assignments(conn, pid)
        capacity = int(row["capacity"])
        return {
            "partner_id": pid,
            "name": row["name"],
            "contact_phone": row["contact_phone"],
            "status": row.get("status", "ACTIVE"),
            "supported_pincodes": pincodes,
            "supported_services": services,
            "capacity": capacity,
            "active_assignments": active,
            "available_capacity": max(0, capacity - active),
            "created_at": to_iso_z(row["created_at"]),
        }

    def get_idempotency_record(self, conn: Connection, idempotency_key: str) -> dict[str, Any] | None:
        row = conn.execute(
            text(
                """
                SELECT idempotency_key, request_hash, request_id, created_at
                FROM idempotency_keys
                WHERE idempotency_key = :key
                """
            ),
            {"key": idempotency_key},
        ).mappings().first()
        if not row:
            return None
        d = dict(row)
        d["created_at"] = to_iso_z(d["created_at"])
        return d

    def insert_idempotency_record(
        self,
        conn: Connection,
        *,
        idempotency_key: str,
        request_hash: str,
        request_id: str,
        created_at: datetime,
    ) -> None:
        conn.execute(
            text(
                """
                INSERT INTO idempotency_keys (idempotency_key, request_hash, request_id, created_at)
                VALUES (:idempotency_key, :request_hash, :request_id, :created_at)
                """
            ),
            {
                "idempotency_key": idempotency_key,
                "request_hash": request_hash,
                "request_id": request_id,
                "created_at": created_at,
            },
        )

    def insert_request(self, conn: Connection, record: dict[str, Any]) -> None:
        conn.execute(
            text(
                """
                INSERT INTO assistance_requests (
                    request_id, policy_id, vehicle_registration, contact_name, contact_phone,
                    issue_type, pincode, location_note, status, assigned_partner_id,
                    version, created_at, updated_at
                ) VALUES (
                    :request_id, :policy_id, :vehicle_registration, :contact_name, :contact_phone,
                    :issue_type, :pincode, :location_note, :status, :assigned_partner_id,
                    :version, :created_at, :updated_at
                )
                """
            ),
            record,
        )

    def insert_status_history(
        self,
        conn: Connection,
        *,
        request_id: str,
        previous_status: str | None,
        new_status: str,
        changed_by: str,
        note: str,
        changed_at: datetime,
    ) -> None:
        conn.execute(
            text(
                """
                INSERT INTO request_status_history (
                    request_id, previous_status, new_status, changed_by, note, changed_at
                ) VALUES (
                    :request_id, :previous_status, :new_status, :changed_by, :note, :changed_at
                )
                """
            ),
            {
                "request_id": request_id,
                "previous_status": previous_status,
                "new_status": new_status,
                "changed_by": changed_by,
                "note": note,
                "changed_at": changed_at,
            },
        )

    def get_request(
        self, conn: Connection, request_id: str, *, include_history: bool = True
    ) -> dict[str, Any] | None:
        row = conn.execute(
            text(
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
                WHERE r.request_id = :request_id
                """
            ),
            {"request_id": request_id},
        ).mappings().first()
        if not row:
            return None
        return self._serialize_request(conn, dict(row), include_history=include_history)

    def list_requests(
        self,
        conn: Connection,
        *,
        policy_id: str | None = None,
        status: str | None = None,
        pincode: str | None = None,
        issue_type: str | None = None,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {
            "policy_id": policy_id or None,
            "status": status or None,
            "pincode": pincode or None,
            "issue_type": issue_type or None,
        }
        rows = conn.execute(
            text(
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
                WHERE (CAST(:policy_id AS text) IS NULL OR r.policy_id = :policy_id)
                  AND (CAST(:status AS text) IS NULL OR r.status = :status)
                  AND (CAST(:pincode AS varchar(6)) IS NULL OR r.pincode = :pincode)
                  AND (CAST(:issue_type AS text) IS NULL OR r.issue_type = :issue_type)
                ORDER BY r.created_at DESC, r.request_id DESC
                """
            ),
            params,
        ).mappings().all()
        return [self._serialize_request(conn, dict(row), include_history=False) for row in rows]

    def list_completed_request_ids(self, conn: Connection) -> list[str]:
        return list(
            conn.execute(
                text(
                    "SELECT request_id FROM assistance_requests WHERE status = 'COMPLETED' ORDER BY updated_at DESC"
                )
            ).scalars().all()
        )

    def get_status_history(self, conn: Connection, request_id: str) -> list[dict[str, Any]]:
        rows = conn.execute(
            text(
                """
                SELECT id, request_id, previous_status, new_status, changed_by, note, changed_at
                FROM request_status_history
                WHERE request_id = :request_id
                ORDER BY id ASC
                """
            ),
            {"request_id": request_id},
        ).mappings().all()
        return [
            {
                "id": int(r["id"]),
                "request_id": r["request_id"],
                "previous_status": r["previous_status"],
                "new_status": r["new_status"],
                "changed_by": r["changed_by"],
                "note": r["note"],
                "changed_at": to_iso_z(r["changed_at"]),
            }
            for r in rows
        ]

    def assign_partner(
        self,
        conn: Connection,
        *,
        request_id: str,
        partner_id: str,
        updated_at: datetime,
    ) -> None:
        conn.execute(
            text(
                """
                UPDATE assistance_requests
                SET status = 'ASSIGNED',
                    assigned_partner_id = :partner_id,
                    version = version + 1,
                    updated_at = :updated_at
                WHERE request_id = :request_id
                """
            ),
            {"partner_id": partner_id, "updated_at": updated_at, "request_id": request_id},
        )

    def update_status(
        self,
        conn: Connection,
        *,
        request_id: str,
        new_status: str,
        updated_at: datetime,
    ) -> None:
        conn.execute(
            text(
                """
                UPDATE assistance_requests
                SET status = :new_status,
                    version = version + 1,
                    updated_at = :updated_at
                WHERE request_id = :request_id
                """
            ),
            {"new_status": new_status, "updated_at": updated_at, "request_id": request_id},
        )

    def _serialize_request(
        self,
        conn: Connection,
        row: dict[str, Any],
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
            "created_at": to_iso_z(row["created_at"]),
            "updated_at": to_iso_z(row["updated_at"]),
        }
        if include_history:
            data["status_history"] = self.get_status_history(conn, row["request_id"])
        return data
