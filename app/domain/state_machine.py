from __future__ import annotations

from app.domain.errors import ConflictError
from app.domain.models import RequestStatus

ALLOWED_TRANSITIONS: dict[RequestStatus, frozenset[RequestStatus]] = {
    RequestStatus.OPEN: frozenset({RequestStatus.ASSIGNED, RequestStatus.CANCELLED}),
    RequestStatus.ASSIGNED: frozenset({RequestStatus.EN_ROUTE, RequestStatus.CANCELLED}),
    RequestStatus.EN_ROUTE: frozenset({RequestStatus.ARRIVED}),
    RequestStatus.ARRIVED: frozenset({RequestStatus.COMPLETED}),
    RequestStatus.COMPLETED: frozenset(),
    RequestStatus.CANCELLED: frozenset(),
}

TERMINAL_STATUSES: frozenset[RequestStatus] = frozenset(
    {RequestStatus.COMPLETED, RequestStatus.CANCELLED}
)

CANCELLABLE_STATUSES: frozenset[RequestStatus] = frozenset(
    {RequestStatus.OPEN, RequestStatus.ASSIGNED}
)


def allowed_next_statuses(current: RequestStatus | str) -> list[str]:
    curr = RequestStatus(current)
    order = [
        RequestStatus.ASSIGNED,
        RequestStatus.EN_ROUTE,
        RequestStatus.ARRIVED,
        RequestStatus.COMPLETED,
        RequestStatus.CANCELLED,
    ]
    allowed = ALLOWED_TRANSITIONS[curr]
    return [status.value for status in order if status in allowed]


def is_valid_transition(current: RequestStatus | str, target: RequestStatus | str) -> bool:
    curr = RequestStatus(current)
    nxt = RequestStatus(target)
    return nxt in ALLOWED_TRANSITIONS[curr]


def validate_transition(
    current: RequestStatus | str,
    target: RequestStatus | str,
    *,
    via_assignment: bool = False,
) -> None:
    curr = RequestStatus(current)
    nxt = RequestStatus(target)

    if curr == nxt:
        raise ConflictError(
            f"Request is already in status '{curr.value}'.",
            error_code="INVALID_STATE_TRANSITION",
            details={
                "current_status": curr.value,
                "attempted_status": nxt.value,
                "allowed_transitions": allowed_next_statuses(curr),
            },
        )

    if curr in TERMINAL_STATUSES:
        raise ConflictError(
            f"Request in terminal status '{curr.value}' cannot be transitioned to '{nxt.value}'.",
            error_code="TERMINAL_STATE_IMMUTABLE",
            details={
                "current_status": curr.value,
                "attempted_status": nxt.value,
                "allowed_transitions": [],
            },
        )

    if nxt == RequestStatus.ASSIGNED and not via_assignment:
        raise ConflictError(
            "Transitioning to 'ASSIGNED' requires assigning an eligible service partner via the assignment endpoint.",
            error_code="ASSIGNMENT_REQUIRED",
            details={
                "current_status": curr.value,
                "attempted_status": nxt.value,
                "allowed_transitions": allowed_next_statuses(curr),
            },
        )

    if nxt not in ALLOWED_TRANSITIONS[curr]:
        raise ConflictError(
            f"Invalid status transition from '{curr.value}' to '{nxt.value}'.",
            error_code="INVALID_STATE_TRANSITION",
            details={
                "current_status": curr.value,
                "attempted_status": nxt.value,
                "allowed_transitions": allowed_next_statuses(curr),
            },
        )
