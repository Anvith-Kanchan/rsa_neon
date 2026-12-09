from __future__ import annotations

import re
from typing import Any

_PHONE_RE = re.compile(r"(?:\+?\d[\d\-\s\(\)]{8,16}\d)")
_VEHICLE_RE = re.compile(r"\b[A-Z]{2}[\s\-]?\d{1,2}[\s\-]?[A-Z]{1,3}[\s\-]?\d{3,4}\b", re.IGNORECASE)
_POLICY_RE = re.compile(r"\b(?:RSA|BASIC|EXPIRED|POL)[\-_]\d{2,10}\b", re.IGNORECASE)
_EMAIL_RE = re.compile(r"[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+")


def redact_free_text(text: str, *, extra_identifiers: list[str] | None = None) -> str:
    """Removes direct PII (names, phones, vehicle registrations, policy IDs, emails) from text."""
    if not text:
        return ""
    sanitized = text
    for identifier in extra_identifiers or []:
        cleaned = (identifier or "").strip()
        if len(cleaned) >= 3:
            sanitized = re.sub(re.escape(cleaned), "[REDACTED]", sanitized, flags=re.IGNORECASE)
    sanitized = _EMAIL_RE.sub("[REDACTED_EMAIL]", sanitized)
    sanitized = _PHONE_RE.sub("[REDACTED_PHONE]", sanitized)
    sanitized = _VEHICLE_RE.sub("[REDACTED_VEHICLE]", sanitized)
    sanitized = _POLICY_RE.sub("[REDACTED_POLICY]", sanitized)
    return re.sub(r"\s+", " ", sanitized).strip()


def build_redacted_incident_document(
    request_record: dict[str, Any],
    status_history: list[dict[str, Any]],
) -> tuple[str, str, dict[str, Any]]:
    """Builds a PII-free incident title, searchable text, and metadata for pgvector indexing."""
    extra_pii = [
        str(request_record.get("contact_name") or ""),
        str(request_record.get("policy_holder_name") or ""),
        str(request_record.get("contact_phone") or ""),
        str(request_record.get("vehicle_registration") or ""),
        str(request_record.get("policy_id") or ""),
    ]

    issue_type = str(request_record.get("issue_type") or "Unknown")
    pincode = str(request_record.get("pincode") or "")
    status = str(request_record.get("status") or "")
    request_id = str(request_record.get("request_id") or "")
    location_context = redact_free_text(
        str(request_record.get("location_note") or ""),
        extra_identifiers=extra_pii,
    )

    operational_notes: list[str] = []
    resolution_notes: list[str] = []
    for entry in status_history:
        raw_note = str(entry.get("note") or "").strip()
        if not raw_note:
            continue
        cleaned_note = redact_free_text(raw_note, extra_identifiers=extra_pii)
        if not cleaned_note:
            continue
        new_st = str(entry.get("new_status") or "")
        if new_st == "COMPLETED":
            resolution_notes.append(cleaned_note)
        elif new_st in {"ASSIGNED", "EN_ROUTE", "ARRIVED", "CANCELLED"}:
            operational_notes.append(f"{new_st}: {cleaned_note}")

    title = f"{issue_type} incident in pincode {pincode} ({status})"
    sections = [
        f"Incident Reference: {request_id}",
        f"Service Category / Issue Type: {issue_type}",
        f"Coarse Area Pincode: {pincode}",
        f"Completion Outcome: {status}",
    ]
    if location_context:
        sections.append(f"Area & Symptom Context: {location_context}")
    if operational_notes:
        sections.append("Operational Notes: " + " | ".join(operational_notes))
    if resolution_notes:
        sections.append("Resolution Summary: " + " | ".join(resolution_notes))
    else:
        sections.append("Resolution Summary: Standard roadside service completed.")

    document_text = "\n".join(sections)
    metadata = {
        "incident_id": request_id,
        "issue_type": issue_type,
        "pincode": pincode,
        "status": status,
        "service_category": issue_type,
        "created_at": str(request_record.get("created_at") or ""),
        "updated_at": str(request_record.get("updated_at") or ""),
        "redacted": True,
    }
    return title, document_text, metadata


def build_non_pii_outbox_payload(
    *,
    event_type: str,
    request_record: dict[str, Any],
    previous_status: str | None = None,
    actor: str = "",
) -> dict[str, Any]:
    """Constructs minimal, PII-free event payloads for transactional outbox & Redis Streams."""
    return {
        "event_type": event_type,
        "request_id": request_record["request_id"],
        "issue_type": request_record["issue_type"],
        "pincode": request_record["pincode"],
        "previous_status": previous_status,
        "status": request_record["status"],
        "assigned_partner_id": request_record.get("assigned_partner_id"),
        "version": int(request_record.get("version", 1)),
        "actor_role": actor.split(":", 1)[0] if actor else "system",
        "occurred_at": str(request_record.get("updated_at") or request_record.get("created_at") or ""),
    }
