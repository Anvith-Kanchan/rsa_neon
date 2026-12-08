from __future__ import annotations

import hashlib
import json
import uuid
from typing import Any

from app.database import Database, utc_now_iso
from app.domain.errors import (
    BusinessRuleError,
    ConflictError,
    NotFoundError,
    ValidationAppError,
)
from app.domain.models import (
    AssignPartnerInput,
    CancelRequestInput,
    CreateAssistanceRequestInput,
    ISSUE_TYPE_LOOKUP,
    PINCODE_RE,
    RequestStatus,
    UpdateStatusInput,
)
from app.domain.state_machine import validate_transition
from app.repositories.assist_repository import AssistRepository


class AssistService:
    """Transactional service enforcing policy, partner, state-machine, idempotency, concurrency, and audit rules."""

    def __init__(self, db: Database, repo: AssistRepository | None = None) -> None:
        self.db = db
        self.repo = repo or AssistRepository()

    @staticmethod
    def _hash_payload(canonical_payload: dict[str, Any]) -> str:
        encoded = json.dumps(canonical_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    @staticmethod
    def _validate_idempotency_key(raw_key: str | None) -> str | None:
        if raw_key is None:
            return None
        cleaned = raw_key.strip()
        if not cleaned:
            raise ValidationAppError(
                "Idempotency-Key header cannot be empty when provided.",
                details={"header": "Idempotency-Key"},
            )
        if len(cleaned) > 128:
            raise ValidationAppError(
                "Idempotency-Key header must not exceed 128 characters.",
                details={"header": "Idempotency-Key", "max_length": 128},
            )
        return cleaned

    def list_policies(self) -> list[dict[str, Any]]:
        with self.db.read_connection() as conn:
            return self.repo.list_policies(conn)

    def list_partners(self) -> list[dict[str, Any]]:
        with self.db.read_connection() as conn:
            return self.repo.list_partners(conn)

    def create_request(
        self,
        payload: CreateAssistanceRequestInput,
        *,
        idempotency_key: str | None = None,
    ) -> tuple[dict[str, Any], bool]:
        """Creates an assistance request or replays an identical idempotent submission.

        Returns (request_dict, is_replayed).
        """
        key = self._validate_idempotency_key(idempotency_key)
        payload_hash = self._hash_payload(payload.canonical_payload())

        with self.db.write_transaction() as conn:
            # 1. Check idempotency key inside the write transaction to serialize concurrent retries.
            if key is not None:
                existing_key = self.repo.get_idempotency_record(conn, key)
                if existing_key is not None:
                    if existing_key["request_hash"] != payload_hash:
                        raise ConflictError(
                            "Idempotency-Key was already used with a different request payload.",
                            error_code="IDEMPOTENCY_CONFLICT",
                            details={
                                "idempotency_key": key,
                                "existing_request_id": existing_key["request_id"],
                            },
                        )
                    existing_request = self.repo.get_request(
                        conn, existing_key["request_id"], include_history=True
                    )
                    if existing_request is None:
                        raise NotFoundError(
                            "Original request referenced by Idempotency-Key was not found.",
                            error_code="REQUEST_NOT_FOUND",
                        )
                    return existing_request, True

            # 2. Enforce policy eligibility rules.
            policy = self.repo.get_policy(conn, payload.policy_id)
            if policy is None:
                raise NotFoundError(
                    f"Policy '{payload.policy_id}' does not exist.",
                    error_code="POLICY_NOT_FOUND",
                    details={"policy_id": payload.policy_id},
                )
            if policy["status"] != "ACTIVE":
                raise BusinessRuleError(
                    f"Policy '{payload.policy_id}' is not active (current status: {policy['status']}).",
                    error_code="POLICY_INACTIVE",
                    details={
                        "policy_id": payload.policy_id,
                        "policy_status": policy["status"],
                    },
                )
            if not policy["has_rsa_coverage"]:
                raise BusinessRuleError(
                    f"Policy '{payload.policy_id}' does not include roadside assistance coverage.",
                    error_code="POLICY_NO_RSA_COVERAGE",
                    details={
                        "policy_id": payload.policy_id,
                        "has_rsa_coverage": False,
                    },
                )

            # 3. Create request + initial audit entry + optional idempotency record atomically.
            now = utc_now_iso()
            request_id = f"REQ-{uuid.uuid4().hex[:8].upper()}"
            record = {
                "request_id": request_id,
                "policy_id": payload.policy_id,
                "vehicle_registration": payload.vehicle_registration,
                "contact_name": payload.contact_name,
                "contact_phone": payload.contact_phone,
                "issue_type": payload.issue_type.value,
                "pincode": payload.pincode,
                "location_note": payload.location_note,
                "status": RequestStatus.OPEN.value,
                "assigned_partner_id": None,
                "version": 1,
                "created_at": now,
                "updated_at": now,
            }
            self.repo.insert_request(conn, record)
            self.repo.insert_status_history(
                conn,
                request_id=request_id,
                previous_status=None,
                new_status=RequestStatus.OPEN.value,
                changed_by=f"customer:{payload.policy_id}",
                note="Roadside assistance request accepted after policy eligibility verification.",
                changed_at=now,
            )
            if key is not None:
                self.repo.insert_idempotency_record(
                    conn,
                    idempotency_key=key,
                    request_hash=payload_hash,
                    request_id=request_id,
                    created_at=now,
                )

            created = self.repo.get_request(conn, request_id, include_history=True)
            assert created is not None
            return created, False

    def list_requests(
        self,
        *,
        policy_id: str | None = None,
        status: str | None = None,
        pincode: str | None = None,
        issue_type: str | None = None,
    ) -> list[dict[str, Any]]:
        norm_policy = policy_id.strip().upper() if policy_id and policy_id.strip() else None

        norm_status: str | None = None
        if status and status.strip():
            candidate = status.strip().upper()
            try:
                norm_status = RequestStatus(candidate).value
            except ValueError as exc:
                allowed = [s.value for s in RequestStatus]
                raise ValidationAppError(
                    f"Invalid status filter '{status}'.",
                    details={"allowed_statuses": allowed},
                ) from exc

        norm_pincode: str | None = None
        if pincode and pincode.strip():
            candidate = pincode.strip()
            if not PINCODE_RE.match(candidate):
                raise ValidationAppError(
                    f"Invalid pincode filter '{pincode}'. Must be a 6-digit Indian pincode.",
                    details={"pincode": pincode},
                )
            norm_pincode = candidate

        norm_issue: str | None = None
        if issue_type and issue_type.strip():
            matched = ISSUE_TYPE_LOOKUP.get(issue_type.strip().lower())
            if matched is None:
                raise ValidationAppError(
                    f"Invalid issue_type filter '{issue_type}'.",
                    details={"allowed_issue_types": [i.value for i in ISSUE_TYPE_LOOKUP.values()]},
                )
            norm_issue = matched.value

        with self.db.read_connection() as conn:
            return self.repo.list_requests(
                conn,
                policy_id=norm_policy,
                status=norm_status,
                pincode=norm_pincode,
                issue_type=norm_issue,
            )

    def get_request(self, request_id: str) -> dict[str, Any]:
        req_id = request_id.strip().upper()
        with self.db.read_connection() as conn:
            req = self.repo.get_request(conn, req_id, include_history=True)
            if req is None:
                raise NotFoundError(
                    f"Assistance request '{req_id}' was not found.",
                    error_code="REQUEST_NOT_FOUND",
                    details={"request_id": req_id},
                )
            return req

    def get_request_history(self, request_id: str) -> list[dict[str, Any]]:
        req_id = request_id.strip().upper()
        with self.db.read_connection() as conn:
            req = self.repo.get_request(conn, req_id, include_history=False)
            if req is None:
                raise NotFoundError(
                    f"Assistance request '{req_id}' was not found.",
                    error_code="REQUEST_NOT_FOUND",
                    details={"request_id": req_id},
                )
            return self.repo.get_status_history(conn, req_id)

    def find_eligible_partners(
        self,
        request_id: str,
        *,
        include_ineligible: bool = False,
    ) -> dict[str, Any]:
        req_id = request_id.strip().upper()
        with self.db.read_connection() as conn:
            req = self.repo.get_request(conn, req_id, include_history=False)
            if req is None:
                raise NotFoundError(
                    f"Assistance request '{req_id}' was not found.",
                    error_code="REQUEST_NOT_FOUND",
                    details={"request_id": req_id},
                )

            partners = self.repo.list_partners(conn)
            eligible: list[dict[str, Any]] = []
            ineligible: list[dict[str, Any]] = []

            for partner in partners:
                reasons: list[str] = []
                if req["pincode"] not in partner["supported_pincodes"]:
                    reasons.append(f"Does not serve pincode {req['pincode']}")
                if req["issue_type"] not in partner["supported_services"]:
                    reasons.append(f"Does not support service '{req['issue_type']}'")
                if partner["available_capacity"] <= 0:
                    reasons.append(
                        f"At full capacity ({partner['active_assignments']}/{partner['capacity']} active)"
                    )

                if not reasons:
                    eligible.append({**partner, "eligible": True, "ineligibility_reasons": []})
                else:
                    ineligible.append(
                        {**partner, "eligible": False, "ineligibility_reasons": reasons}
                    )

            result: dict[str, Any] = {
                "request_id": req["request_id"],
                "request_status": req["status"],
                "pincode": req["pincode"],
                "issue_type": req["issue_type"],
                "can_assign": req["status"] == RequestStatus.OPEN.value,
                "eligible_partners": eligible,
            }
            if include_ineligible:
                result["ineligible_partners"] = ineligible
            return result

    def assign_partner(self, request_id: str, payload: AssignPartnerInput) -> dict[str, Any]:
        """Atomically verifies request state, partner eligibility, and live capacity before assigning."""
        req_id = request_id.strip().upper()
        with self.db.write_transaction() as conn:
            req = self.repo.get_request(conn, req_id, include_history=False)
            if req is None:
                raise NotFoundError(
                    f"Assistance request '{req_id}' was not found.",
                    error_code="REQUEST_NOT_FOUND",
                    details={"request_id": req_id},
                )

            # Enforce state machine: only OPEN -> ASSIGNED is valid.
            validate_transition(req["status"], RequestStatus.ASSIGNED, via_assignment=True)

            partner = self.repo.get_partner(conn, payload.partner_id)
            if partner is None:
                raise NotFoundError(
                    f"Service partner '{payload.partner_id}' does not exist.",
                    error_code="PARTNER_NOT_FOUND",
                    details={"partner_id": payload.partner_id},
                )

            # Enforce pincode & service capability rules.
            if req["pincode"] not in partner["supported_pincodes"]:
                raise BusinessRuleError(
                    f"Partner '{partner['partner_id']}' does not serve pincode '{req['pincode']}'.",
                    error_code="PARTNER_PINCODE_MISMATCH",
                    details={
                        "partner_id": partner["partner_id"],
                        "requested_pincode": req["pincode"],
                        "supported_pincodes": partner["supported_pincodes"],
                    },
                )

            if req["issue_type"] not in partner["supported_services"]:
                raise BusinessRuleError(
                    f"Partner '{partner['partner_id']}' does not support service '{req['issue_type']}'.",
                    error_code="PARTNER_SERVICE_UNSUPPORTED",
                    details={
                        "partner_id": partner["partner_id"],
                        "requested_issue_type": req["issue_type"],
                        "supported_services": partner["supported_services"],
                    },
                )

            # Re-verify capacity inside the serialized BEGIN IMMEDIATE transaction.
            active_count = self.repo.count_partner_active_assignments(conn, partner["partner_id"])
            if active_count >= partner["capacity"]:
                raise ConflictError(
                    f"Partner '{partner['partner_id']}' has no available capacity "
                    f"({active_count}/{partner['capacity']} active).",
                    error_code="PARTNER_CAPACITY_EXCEEDED",
                    details={
                        "partner_id": partner["partner_id"],
                        "capacity": partner["capacity"],
                        "active_assignments": active_count,
                    },
                )

            now = utc_now_iso()
            self.repo.assign_partner(
                conn,
                request_id=req_id,
                partner_id=partner["partner_id"],
                updated_at=now,
            )
            audit_note = (
                payload.note
                or f"Assigned service partner {partner['partner_id']} ({partner['name']})."
            )
            self.repo.insert_status_history(
                conn,
                request_id=req_id,
                previous_status=req["status"],
                new_status=RequestStatus.ASSIGNED.value,
                changed_by=payload.actor,
                note=audit_note,
                changed_at=now,
            )
            updated = self.repo.get_request(conn, req_id, include_history=True)
            assert updated is not None
            return updated

    def update_status(self, request_id: str, payload: UpdateStatusInput) -> dict[str, Any]:
        req_id = request_id.strip().upper()
        with self.db.write_transaction() as conn:
            req = self.repo.get_request(conn, req_id, include_history=False)
            if req is None:
                raise NotFoundError(
                    f"Assistance request '{req_id}' was not found.",
                    error_code="REQUEST_NOT_FOUND",
                    details={"request_id": req_id},
                )

            validate_transition(req["status"], payload.status, via_assignment=False)

            now = utc_now_iso()
            self.repo.update_status(
                conn,
                request_id=req_id,
                new_status=payload.status.value,
                updated_at=now,
            )
            audit_note = (
                payload.note
                or f"Status updated from {req['status']} to {payload.status.value}."
            )
            self.repo.insert_status_history(
                conn,
                request_id=req_id,
                previous_status=req["status"],
                new_status=payload.status.value,
                changed_by=payload.actor,
                note=audit_note,
                changed_at=now,
            )
            updated = self.repo.get_request(conn, req_id, include_history=True)
            assert updated is not None
            return updated

    def cancel_request(self, request_id: str, payload: CancelRequestInput) -> dict[str, Any]:
        status_payload = UpdateStatusInput(
            status=RequestStatus.CANCELLED,
            actor=payload.actor,
            note=(payload.reason or "").strip() or "Request cancelled.",
        )
        return self.update_status(request_id, status_payload)
