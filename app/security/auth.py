from __future__ import annotations

import hmac
from dataclasses import dataclass
from typing import Iterable

from werkzeug.wrappers import Request

from app.domain.errors import AppError


@dataclass(frozen=True)
class Principal:
    subject: str
    role: str
    policy_id: str | None = None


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

    for entry in token_registry:
        if hmac.compare_digest(supplied, entry["token"]):
            return Principal(
                subject=entry["subject"],
                role=entry["role"],
                policy_id=entry.get("policy_id") or None,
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
