from __future__ import annotations

import hashlib
import hmac
from datetime import datetime, timezone
from dataclasses import dataclass
from typing import Iterable

from werkzeug.wrappers import Request

from app.domain.errors import AppError


@dataclass(frozen=True)
class Principal:
    subject: str
    role: str
    policy_id: str | None = None
    token_id: str | None = None


def authenticate_request(
    request: Request,
    *,
    enabled: bool,
    token_registry: Iterable[dict[str, str]],
) -> Principal:
    if not enabled:
        return Principal(subject="local-development", role="admin")

    header = request.headers.get("Authorization", "")
    scheme, _, supplied = header.partition(" ")
    if scheme.lower() != "bearer" or not supplied:
        raise AppError(
            "A valid Bearer access token is required.",
            status_code=401,
            error_code="UNAUTHENTICATED",
        )

    if len(supplied) > 512 or any(char.isspace() for char in supplied):
        raise AppError("The supplied access token is invalid.", status_code=401, error_code="INVALID_ACCESS_TOKEN")

    supplied_hash = hashlib.sha256(supplied.encode("utf-8")).hexdigest()
    for entry in token_registry:
        expected_hash = entry.get("token_hash") or ""
        matches = (
            hmac.compare_digest(supplied_hash, expected_hash)
            if expected_hash
            else hmac.compare_digest(supplied, entry.get("token", ""))
        )
        if not matches:
            continue
        expires_at = entry.get("expires_at") or ""
        if expires_at:
            try:
                expiry = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
            except ValueError:
                continue
            if expiry.tzinfo is None or expiry <= datetime.now(timezone.utc):
                continue
        return Principal(
            subject=entry["subject"],
            role=entry["role"],
            policy_id=entry.get("policy_id") or None,
            token_id=entry.get("token_id") or None,
        )

    raise AppError(
        "The supplied access token is invalid.",
        status_code=401,
        error_code="INVALID_ACCESS_TOKEN",
    )


def require_roles(principal: Principal, *allowed: str) -> None:
    if principal.role not in allowed:
        raise AppError(
            "Your access token does not grant permission for this operation.",
            status_code=403,
            error_code="FORBIDDEN",
            details={"required_roles": list(allowed), "actual_role": principal.role},
        )
