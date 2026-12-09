from __future__ import annotations

import hashlib
import json
import logging
import uuid
from typing import Any

from app.database import Database, utc_now
from app.domain.errors import BusinessRuleError, ConflictError, NotFoundError
from app.domain.models import (
    AssignPartnerInput,
    CancelRequestInput,
    CreateAssistanceRequestInput,
    IssueType,
    PartnerStatus,
    PolicyStatus,
    RequestStatus,
    STATUS_TO_EVENT_TYPE,
    UpdateStatusInput,
)
from app.domain.redaction import build_non_pii_outbox_payload
from app.domain.state_machine import CANCELLABLE_STATUSES, validate_transition
from app.infrastructure.redis.client import RedisRuntime
from app.repositories.assist_repository import AssistRepository
from app.repositories.outbox_repository import OutboxRepository

logger = logging.getLogger("acko.assist_service")


def _compute_payload_hash(canonical_payload: dict[str, str]) -> str:
    serialized = json.dumps(canonical_payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def _generate_request_id() -> str:
    return f"REQ-{uuid.uuid4().hex[:8].upper()}"


class AssistService:
    """Authoritative transactional service layer backed by PostgreSQL + Outbox + optional Redis cache."""

    def __init__(
        self,
        db: Database,
        *,
        repo: AssistRepository | None = None,
        outbox_repo: OutboxRepository | None = None,
        redis_runtime: RedisRuntime | None = None,
        cache_ttl_seconds: int = 15,
    ) -> None:
        self.db = db
        self.repo = repo or AssistRepository()
        self.outbox_repo = outbox_repo or OutboxRepository()
        self.redis = redis_runtime
        self.cache_ttl_seconds = cache_ttl_seconds

    @staticmethod
    def _validate_idempotency_key(raw_key: str | None) -> str | None:
        if raw_key is None:
            return None
        cleaned = raw_key.strip()
        if not cleaned:
            from app.domain.errors import ValidationAppError
            raise ValidationAppError("Idempotency-Key header cannot be empty when provided.", details={"header": "Idempotency-Key"})
        if len(cleaned) > 128:
            from app.domain.errors import ValidationAppError
            raise ValidationAppError("Idempotency-Key header must not exceed 128 characters.", details={"header": "Idempotency-Key", "max_length": 128})
        return cleaned

    def list_policies(self) -> list[dict[str, Any]]:
        with self.db.read_connection() as conn:
            return self.repo.list_policies(conn)

    def get_policy(self, policy_id: str) -> dict[str, Any]:
        normalized = policy_id.strip().upper()
        with self.db.read_connection() as conn:
            policy = self.repo.get_policy(conn, normalized)
            if not policy:
                raise NotFoundError(
                    f"Policy '{normalized}' was not found.",
                    error_code="POLICY_NOT_FOUND",
                    details={"policy_id": normalized},
                )
            return policy

    def list_partners(self, *, bypass_cache: bool = False) -> list[dict[str, Any]]:
        cache_key = "rsa:cache:partners:list"
        if self.redis and not bypass_cache:
            cached = self.redis.get_json(cache_key)
            if isinstance(cached, list):
                return cached

        with self.db.read_connection() as conn:
            partners = self.repo.list_partners(conn)

        if self.redis:
            self.redis.set_json(cache_key, partners, ttl_seconds=self.cache_ttl_seconds)
        return partners

    def get_partner(self, partner_id: str) -> dict[str, Any]:
        normalized = partner_id.strip().upper()
        with self.db.read_connection() as conn:
            partner = self.repo.get_partner(conn, normalized)
            if not partner:
                raise NotFoundError(
                    f"Service partner '{normalized}' was not found.",
                    error_code="PARTNER_NOT_FOUND",
                    details={"partner_id": normalized},
                )
            return partner

    def list_requests(
        self,
        *,
        policy_id: str | None = None,
        status: str | None = None,
        pincode: str | None = None,
        issue_type: str | None = None,
    ) -> list[dict[str, Any]]:
        from app.domain.errors import ValidationAppError
        from app.domain.models import PINCODE_RE

        norm_policy = policy_id.strip().upper() if policy_id and policy_id.strip() else None
        norm_status = None
        if status and status.strip():
            candidate = status.strip().upper()
            try:
                norm_status = RequestStatus(candidate).value
            except ValueError as exc:
                raise ValidationAppError(
                    f"Invalid status filter '{status}'.",
                    details={"allowed_statuses": [item.value for item in RequestStatus]},
                ) from exc

        norm_pincode = None
        if pincode and pincode.strip():
            candidate = pincode.strip()
            if not PINCODE_RE.match(candidate):
                raise ValidationAppError(
                    f"Invalid pincode filter '{pincode}'.",
                    details={"pincode": pincode},
                )
            norm_pincode = candidate

        norm_issue = None
        if issue_type and issue_type.strip():
            lookup = {item.value.lower(): item.value for item in IssueType}
            norm_issue = lookup.get(issue_type.strip().lower())
            if norm_issue is None:
                raise ValidationAppError(
                    f"Invalid issue_type filter '{issue_type}'.",
                    details={"allowed_issue_types": list(lookup.values())},
                )

        with self.db.read_connection() as conn:
            return self.repo.list_requests(
                conn,
                policy_id=norm_policy,
                status=norm_status,
                pincode=norm_pincode,
                issue_type=norm_issue,
            )

    def get_request(self, request_id: str, *, bypass_cache: bool = False) -> dict[str, Any]:
        normalized = request_id.strip().upper()
        cache_key = f"rsa:cache:request:{normalized}"
        if self.redis and not bypass_cache:
            cached = self.redis.get_json(cache_key)
            if isinstance(cached, dict):
                return cached

        with self.db.read_connection() as conn:
            request_record = self.repo.get_request(conn, normalized, include_history=True)
            if not request_record:
                raise NotFoundError(
                    f"Assistance request '{normalized}' was not found.",
                    error_code="REQUEST_NOT_FOUND",
                    details={"request_id": normalized},
                )

        if self.redis:
            self.redis.set_json(cache_key, request_record, ttl_seconds=self.cache_ttl_seconds)
        return request_record

    def find_eligible_partners(
        self,
        request_id: str,
        *,
        include_ineligible: bool = False,
    ) -> dict[str, Any]:
        normalized = request_id.strip().upper()
        with self.db.read_connection() as conn:
            request_record = self.repo.get_request(conn, normalized, include_history=False)
            if request_record is None:
                raise NotFoundError(
                    f"Assistance request '{normalized}' was not found.",
                    error_code="REQUEST_NOT_FOUND",
                    details={"request_id": normalized},
                )

            eligible: list[dict[str, Any]] = []
            ineligible: list[dict[str, Any]] = []
            for partner in self.repo.list_partners(conn):
                reasons: list[str] = []
                if partner["status"] != PartnerStatus.ACTIVE.value:
                    reasons.append(f"Partner is {partner['status']}")
                if request_record["pincode"] not in partner["supported_pincodes"]:
                    reasons.append(f"Does not serve pincode {request_record['pincode']}")
                if request_record["issue_type"] not in partner["supported_services"]:
                    reasons.append(f"Does not support service '{request_record['issue_type']}'")
                if partner["available_capacity"] <= 0:
                    reasons.append(
                        f"At full capacity ({partner['active_assignments']}/{partner['capacity']} active)"
                    )

                candidate = {
                    **partner,
                    "eligible": not reasons,
                    "ineligibility_reasons": reasons,
                }
                (ineligible if reasons else eligible).append(candidate)

            result: dict[str, Any] = {
                "request_id": request_record["request_id"],
                "request_status": request_record["status"],
                "pincode": request_record["pincode"],
                "issue_type": request_record["issue_type"],
                "can_assign": request_record["status"] == RequestStatus.OPEN.value,
                "eligible_partners": eligible,
            }
            if include_ineligible:
                result["ineligible_partners"] = ineligible
            return result

    def create_request(
        self,
        payload: CreateAssistanceRequestInput,
        *,
        idempotency_key: str | None = None,
        actor: str = "customer",
    ) -> tuple[dict[str, Any], bool]:
        cleaned_key = self._validate_idempotency_key(idempotency_key)
        request_hash = _compute_payload_hash(payload.canonical_payload())
        now = utc_now()

        with self.db.write_transaction() as conn:
            if cleaned_key:
                self.repo.acquire_idempotency_lock(conn, cleaned_key)
                existing_idem = self.repo.get_idempotency_record(conn, cleaned_key)
                if existing_idem:
                    if existing_idem["request_hash"] != request_hash:
                        raise ConflictError(
                            "Idempotency-Key was already used with a different request payload.",
                            error_code="IDEMPOTENCY_CONFLICT",
                            details={"idempotency_key": cleaned_key},
                        )
                    existing_request = self.repo.get_request(
                        conn, existing_idem["request_id"], include_history=True
                    )
                    if existing_request is None:
                        raise NotFoundError(
                            f"Stored idempotent request '{existing_idem['request_id']}' not found.",
                            error_code="REQUEST_NOT_FOUND",
                        )
                    return existing_request, True

            policy = self.repo.get_policy(conn, payload.policy_id)
            if not policy:
                raise NotFoundError(
                    f"Policy '{payload.policy_id}' does not exist.",
                    error_code="POLICY_NOT_FOUND",
                    details={"policy_id": payload.policy_id},
                )

            if policy["status"] != PolicyStatus.ACTIVE.value:
                raise BusinessRuleError(
                    f"Policy '{payload.policy_id}' is {policy['status']} and not eligible for roadside assistance.",
                    error_code="POLICY_INACTIVE",
                    details={"policy_id": payload.policy_id, "policy_status": policy["status"]},
                )

            if not policy["has_rsa_coverage"]:
                raise BusinessRuleError(
                    f"Policy '{payload.policy_id}' does not include Roadside Assistance (RSA) coverage.",
                    error_code="POLICY_NO_RSA_COVERAGE",
                    details={"policy_id": payload.policy_id, "has_rsa_coverage": False},
                )

            request_id = _generate_request_id()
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
                changed_by=actor,
                note="Roadside assistance request created after policy RSA eligibility check.",
                changed_at=now,
            )
            if cleaned_key:
                self.repo.insert_idempotency_record(
                    conn,
                    idempotency_key=cleaned_key,
                    request_hash=request_hash,
                    request_id=request_id,
                    created_at=now,
                )

            created = self.repo.get_request(conn, request_id, include_history=True)
            assert created is not None

            outbox_payload = build_non_pii_outbox_payload(
                event_type="REQUEST_CREATED",
                request_record=created,
                previous_status=None,
                actor="customer",
            )
            self.outbox_repo.insert_event(
                conn,
                aggregate_type="ASSISTANCE_REQUEST",
                aggregate_id=request_id,
                event_type="REQUEST_CREATED",
                payload=outbox_payload,
                created_at=now,
            )

        if self.redis:
            self.redis.invalidate_request_cache(request_id)
            self.redis.invalidate_analytics_cache()

        logger.info("request_created request_id=%s policy_id=%s", request_id, payload.policy_id)
        return created, False

    def assign_partner(self, request_id: str, payload: AssignPartnerInput) -> dict[str, Any]:
        normalized_req_id = request_id.strip().upper()
        now = utc_now()

        with self.db.write_transaction() as conn:
            locked_req = self.repo.lock_request_for_update(conn, normalized_req_id)
            if not locked_req:
                raise NotFoundError(
                    f"Assistance request '{normalized_req_id}' was not found.",
                    error_code="REQUEST_NOT_FOUND",
                    details={"request_id": normalized_req_id},
                )

            current_status = locked_req["status"]
            if current_status != RequestStatus.OPEN.value:
                validate_transition(current_status, RequestStatus.ASSIGNED, via_assignment=True)

            partner = self.repo.lock_partner_for_update(conn, payload.partner_id)
            if not partner:
                raise NotFoundError(
                    f"Service partner '{payload.partner_id}' was not found.",
                    error_code="PARTNER_NOT_FOUND",
                    details={"partner_id": payload.partner_id},
                )

            if partner["status"] != PartnerStatus.ACTIVE.value:
                raise BusinessRuleError(
                    f"Partner '{partner['partner_id']}' is currently {partner['status']} and cannot be assigned.",
                    error_code="PARTNER_INACTIVE",
                    details={"partner_id": partner["partner_id"], "status": partner["status"]},
                )

            if locked_req["pincode"] not in partner["supported_pincodes"]:
                raise BusinessRuleError(
                    f"Partner '{partner['partner_id']}' ({partner['name']}) does not cover pincode {locked_req['pincode']}.",
                    error_code="PARTNER_PINCODE_MISMATCH",
                    details={
                        "partner_id": partner["partner_id"],
                        "request_pincode": locked_req["pincode"],
                        "supported_pincodes": partner["supported_pincodes"],
                    },
                )

            if locked_req["issue_type"] not in partner["supported_services"]:
                raise BusinessRuleError(
                    f"Partner '{partner['partner_id']}' ({partner['name']}) does not support '{locked_req['issue_type']}' service.",
                    error_code="PARTNER_SERVICE_UNSUPPORTED",
                    details={
                        "partner_id": partner["partner_id"],
                        "request_issue_type": locked_req["issue_type"],
                        "supported_services": partner["supported_services"],
                    },
                )

            if partner["active_assignments"] >= partner["capacity"]:
                raise ConflictError(
                    f"Partner '{partner['partner_id']}' ({partner['name']}) is at full capacity "
                    f"({partner['active_assignments']}/{partner['capacity']} active requests).",
                    error_code="PARTNER_CAPACITY_EXCEEDED",
                    details={
                        "partner_id": partner["partner_id"],
                        "capacity": partner["capacity"],
                        "active_assignments": partner["active_assignments"],
                    },
                )

            self.repo.assign_partner(
                conn,
                request_id=normalized_req_id,
                partner_id=partner["partner_id"],
                updated_at=now,
            )
            note = payload.note or f"Assigned to {partner['name']} ({partner['partner_id']})."
            self.repo.insert_status_history(
                conn,
                request_id=normalized_req_id,
                previous_status=current_status,
                new_status=RequestStatus.ASSIGNED.value,
                changed_by=payload.actor,
                note=note,
                changed_at=now,
            )
            updated = self.repo.get_request(conn, normalized_req_id, include_history=True)
            assert updated is not None

            outbox_payload = build_non_pii_outbox_payload(
                event_type="PARTNER_ASSIGNED",
                request_record=updated,
                previous_status=current_status,
                actor=payload.actor,
            )
            self.outbox_repo.insert_event(
                conn,
                aggregate_type="ASSISTANCE_REQUEST",
                aggregate_id=normalized_req_id,
                event_type="PARTNER_ASSIGNED",
                payload=outbox_payload,
                created_at=now,
            )

        if self.redis:
            self.redis.invalidate_request_cache(normalized_req_id)
            self.redis.invalidate_partner_cache()
            self.redis.invalidate_analytics_cache()

        logger.info("partner_assigned request_id=%s partner_id=%s", normalized_req_id, payload.partner_id)
        return updated

    def update_status(self, request_id: str, payload: UpdateStatusInput) -> dict[str, Any]:
        normalized_req_id = request_id.strip().upper()
        now = utc_now()

        with self.db.write_transaction() as conn:
            locked_req = self.repo.lock_request_for_update(conn, normalized_req_id)
            if not locked_req:
                raise NotFoundError(
                    f"Assistance request '{normalized_req_id}' was not found.",
                    error_code="REQUEST_NOT_FOUND",
                    details={"request_id": normalized_req_id},
                )

            current_status = locked_req["status"]
            validate_transition(current_status, payload.status, via_assignment=False)

            if payload.status in {
                RequestStatus.EN_ROUTE,
                RequestStatus.ARRIVED,
                RequestStatus.COMPLETED,
            } and not locked_req["assigned_partner_id"]:
                raise ConflictError(
                    f"Cannot move request to '{payload.status.value}' without an assigned partner.",
                    error_code="ASSIGNMENT_REQUIRED",
                )

            self.repo.update_status(
                conn,
                request_id=normalized_req_id,
                new_status=payload.status.value,
                updated_at=now,
            )
            note = payload.note or f"Status transitioned from {current_status} to {payload.status.value}."
            self.repo.insert_status_history(
                conn,
                request_id=normalized_req_id,
                previous_status=current_status,
                new_status=payload.status.value,
                changed_by=payload.actor,
                note=note,
                changed_at=now,
            )
            updated = self.repo.get_request(conn, normalized_req_id, include_history=True)
            assert updated is not None

            event_type = STATUS_TO_EVENT_TYPE.get(payload.status.value, "REQUEST_UPDATED")
            outbox_payload = build_non_pii_outbox_payload(
                event_type=event_type,
                request_record=updated,
                previous_status=current_status,
                actor=payload.actor,
            )
            self.outbox_repo.insert_event(
                conn,
                aggregate_type="ASSISTANCE_REQUEST",
                aggregate_id=normalized_req_id,
                event_type=event_type,
                payload=outbox_payload,
                created_at=now,
            )

        if self.redis:
            self.redis.invalidate_request_cache(normalized_req_id)
            if payload.status in {RequestStatus.COMPLETED, RequestStatus.CANCELLED}:
                self.redis.invalidate_partner_cache()
            self.redis.invalidate_analytics_cache()

        logger.info("status_updated request_id=%s %s->%s", normalized_req_id, current_status, payload.status.value)
        return updated

    def cancel_request(self, request_id: str, payload: CancelRequestInput) -> dict[str, Any]:
        normalized_req_id = request_id.strip().upper()
        now = utc_now()

        with self.db.write_transaction() as conn:
            locked_req = self.repo.lock_request_for_update(conn, normalized_req_id)
            if not locked_req:
                raise NotFoundError(
                    f"Assistance request '{normalized_req_id}' was not found.",
                    error_code="REQUEST_NOT_FOUND",
                    details={"request_id": normalized_req_id},
                )

            current_status = RequestStatus(locked_req["status"])
            if current_status not in CANCELLABLE_STATUSES:
                raise ConflictError(
                    f"Request cannot be cancelled once it is in '{current_status.value}' status. "
                    "Cancellation is only permitted while OPEN or ASSIGNED.",
                    error_code="CANCELLATION_NOT_ALLOWED",
                    details={
                        "current_status": current_status.value,
                        "cancellable_statuses": [s.value for s in CANCELLABLE_STATUSES],
                    },
                )

            self.repo.update_status(
                conn,
                request_id=normalized_req_id,
                new_status=RequestStatus.CANCELLED.value,
                updated_at=now,
            )
            note = payload.reason or "Request cancelled prior to partner dispatch."
            self.repo.insert_status_history(
                conn,
                request_id=normalized_req_id,
                previous_status=current_status.value,
                new_status=RequestStatus.CANCELLED.value,
                changed_by=payload.actor,
                note=note,
                changed_at=now,
            )
            updated = self.repo.get_request(conn, normalized_req_id, include_history=True)
            assert updated is not None

            outbox_payload = build_non_pii_outbox_payload(
                event_type="REQUEST_CANCELLED",
                request_record=updated,
                previous_status=current_status.value,
                actor=payload.actor,
            )
            self.outbox_repo.insert_event(
                conn,
                aggregate_type="ASSISTANCE_REQUEST",
                aggregate_id=normalized_req_id,
                event_type="REQUEST_CANCELLED",
                payload=outbox_payload,
                created_at=now,
            )

        if self.redis:
            self.redis.invalidate_request_cache(normalized_req_id)
            self.redis.invalidate_partner_cache()
            self.redis.invalidate_analytics_cache()

        logger.info("request_cancelled request_id=%s from=%s", normalized_req_id, current_status.value)
        return updated
