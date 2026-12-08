from __future__ import annotations

import unittest

from app.domain.errors import ConflictError
from app.domain.models import RequestStatus
from app.domain.state_machine import (
    allowed_next_statuses,
    is_valid_transition,
    validate_transition,
)


class TestStateMachine(unittest.TestCase):
    def test_valid_forward_and_cancellation_transitions(self) -> None:
        valid_pairs = [
            (RequestStatus.OPEN, RequestStatus.ASSIGNED, True),
            (RequestStatus.OPEN, RequestStatus.CANCELLED, False),
            (RequestStatus.ASSIGNED, RequestStatus.EN_ROUTE, False),
            (RequestStatus.ASSIGNED, RequestStatus.CANCELLED, False),
            (RequestStatus.EN_ROUTE, RequestStatus.ARRIVED, False),
            (RequestStatus.ARRIVED, RequestStatus.COMPLETED, False),
        ]
        for current, target, via_assignment in valid_pairs:
            with self.subTest(current=current.value, target=target.value):
                self.assertTrue(is_valid_transition(current, target))
                validate_transition(current, target, via_assignment=via_assignment)

    def test_direct_assign_without_assignment_workflow_rejected(self) -> None:
        with self.assertRaises(ConflictError) as ctx:
            validate_transition(RequestStatus.OPEN, RequestStatus.ASSIGNED, via_assignment=False)
        self.assertEqual(ctx.exception.error_code, "ASSIGNMENT_REQUIRED")
        self.assertEqual(ctx.exception.status_code, 409)

    def test_invalid_skip_and_backward_transitions_rejected(self) -> None:
        invalid_pairs = [
            (RequestStatus.OPEN, RequestStatus.EN_ROUTE),
            (RequestStatus.OPEN, RequestStatus.ARRIVED),
            (RequestStatus.OPEN, RequestStatus.COMPLETED),
            (RequestStatus.ASSIGNED, RequestStatus.OPEN),
            (RequestStatus.ASSIGNED, RequestStatus.ARRIVED),
            (RequestStatus.ASSIGNED, RequestStatus.COMPLETED),
            (RequestStatus.EN_ROUTE, RequestStatus.OPEN),
            (RequestStatus.EN_ROUTE, RequestStatus.ASSIGNED),
            (RequestStatus.EN_ROUTE, RequestStatus.COMPLETED),
            (RequestStatus.EN_ROUTE, RequestStatus.CANCELLED),
            (RequestStatus.ARRIVED, RequestStatus.OPEN),
            (RequestStatus.ARRIVED, RequestStatus.EN_ROUTE),
            (RequestStatus.ARRIVED, RequestStatus.CANCELLED),
        ]
        for current, target in invalid_pairs:
            with self.subTest(current=current.value, target=target.value):
                self.assertFalse(is_valid_transition(current, target))
                with self.assertRaises(ConflictError) as ctx:
                    validate_transition(current, target)
                self.assertEqual(ctx.exception.status_code, 409)

    def test_terminal_states_cannot_be_reopened(self) -> None:
        for terminal in (RequestStatus.COMPLETED, RequestStatus.CANCELLED):
            self.assertEqual(allowed_next_statuses(terminal), [])
            for target in RequestStatus:
                if target == terminal:
                    continue
                with self.subTest(terminal=terminal.value, target=target.value):
                    with self.assertRaises(ConflictError) as ctx:
                        validate_transition(
                            terminal, target, via_assignment=(target == RequestStatus.ASSIGNED)
                        )
                    self.assertEqual(ctx.exception.error_code, "TERMINAL_STATE_IMMUTABLE")

    def test_same_status_transition_rejected(self) -> None:
        for status in RequestStatus:
            with self.subTest(status=status.value):
                with self.assertRaises(ConflictError) as ctx:
                    validate_transition(status, status)
                self.assertEqual(ctx.exception.error_code, "INVALID_STATE_TRANSITION")


if __name__ == "__main__":
    unittest.main()
