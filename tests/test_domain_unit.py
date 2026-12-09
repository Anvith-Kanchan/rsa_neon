from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from pydantic import ValidationError

from app.domain.errors import ConflictError, NotFoundError
from app.domain.models import CreateAssistanceRequestInput, IssueType, RequestStatus
from app.domain.redaction import (
    build_non_pii_outbox_payload,
    build_redacted_incident_document,
    redact_free_text,
)
from app.domain.state_machine import allowed_next_statuses, is_valid_transition, validate_transition
from app.infrastructure.embeddings.chunker import chunk_text, parse_markdown_frontmatter
from app.infrastructure.embeddings.provider import DeterministicHashEmbeddingProvider
from app.services.assist_service import AssistService
from scripts.migrate_sqlite_to_postgres import (
    convert_sqlite_bool,
    parse_sqlite_timestamp,
    read_sqlite_snapshot,
    validate_snapshot_referential_integrity,
)


class TestDomainStateMachine(unittest.TestCase):
    def test_valid_lifecycle_path(self) -> None:
        self.assertTrue(is_valid_transition(RequestStatus.OPEN, RequestStatus.ASSIGNED))
        self.assertTrue(is_valid_transition(RequestStatus.ASSIGNED, RequestStatus.EN_ROUTE))
        self.assertTrue(is_valid_transition(RequestStatus.EN_ROUTE, RequestStatus.ARRIVED))
        self.assertTrue(is_valid_transition(RequestStatus.ARRIVED, RequestStatus.COMPLETED))
        self.assertTrue(is_valid_transition(RequestStatus.OPEN, RequestStatus.CANCELLED))
        self.assertTrue(is_valid_transition(RequestStatus.ASSIGNED, RequestStatus.CANCELLED))

    def test_blocked_transitions_and_terminal_immutability(self) -> None:
        with self.assertRaises(ConflictError) as ctx:
            validate_transition(RequestStatus.OPEN, RequestStatus.ASSIGNED, via_assignment=False)
        self.assertEqual(ctx.exception.error_code, "ASSIGNMENT_REQUIRED")

        with self.assertRaises(ConflictError) as ctx2:
            validate_transition(RequestStatus.EN_ROUTE, RequestStatus.CANCELLED)
        self.assertEqual(ctx2.exception.error_code, "INVALID_STATE_TRANSITION")

        with self.assertRaises(ConflictError) as ctx3:
            validate_transition(RequestStatus.COMPLETED, RequestStatus.OPEN)
        self.assertEqual(ctx3.exception.error_code, "TERMINAL_STATE_IMMUTABLE")

        self.assertEqual(allowed_next_statuses(RequestStatus.COMPLETED), [])
        self.assertEqual(allowed_next_statuses(RequestStatus.CANCELLED), [])


class TestPayloadValidation(unittest.TestCase):
    def test_normalizes_valid_request(self) -> None:
        req = CreateAssistanceRequestInput(
            policy_id=" rsa-101 ",
            vehicle_registration="ka 01 ab 1234",
            contact_name="Aarav Sharma",
            contact_phone="+91-9876543210",
            issue_type="battery",
            pincode="560102",
            location_note="HSR Sector 2",
        )
        self.assertEqual(req.policy_id, "RSA-101")
        self.assertEqual(req.vehicle_registration, "KA-01-AB-1234")
        self.assertEqual(req.issue_type, IssueType.BATTERY)

    def test_rejects_invalid_pincode(self) -> None:
        with self.assertRaises(ValidationError):
            CreateAssistanceRequestInput(
                policy_id="RSA-101",
                vehicle_registration="KA-01-AB-1234",
                contact_name="Aarav",
                contact_phone="+91-9876543210",
                issue_type="Battery",
                pincode="056102",
            )


class TestEligiblePartnerDiscovery(unittest.TestCase):
    def setUp(self) -> None:
        self.db = MagicMock()
        self.repo = MagicMock()
        self.repo.get_request.return_value = {
            "request_id": "REQ-1",
            "status": "OPEN",
            "pincode": "560102",
            "issue_type": "Battery",
        }
        self.repo.list_partners.return_value = [
            {
                "partner_id": "P-01",
                "name": "Available Partner",
                "status": "ACTIVE",
                "supported_pincodes": ["560102"],
                "supported_services": ["Battery"],
                "available_capacity": 1,
                "active_assignments": 0,
                "capacity": 1,
            },
            {
                "partner_id": "P-02",
                "name": "Unavailable Partner",
                "status": "INACTIVE",
                "supported_pincodes": ["560034"],
                "supported_services": ["Towing"],
                "available_capacity": 0,
                "active_assignments": 1,
                "capacity": 1,
            },
        ]
        self.service = AssistService(self.db, repo=self.repo)

    def test_returns_eligible_partners_and_optional_rejection_reasons(self) -> None:
        result = self.service.find_eligible_partners(" req-1 ", include_ineligible=True)

        self.assertEqual(result["request_id"], "REQ-1")
        self.assertTrue(result["can_assign"])
        self.assertEqual([partner["partner_id"] for partner in result["eligible_partners"]], ["P-01"])
        excluded = result["ineligible_partners"][0]
        self.assertFalse(excluded["eligible"])
        self.assertEqual(
            excluded["ineligibility_reasons"],
            [
                "Partner is INACTIVE",
                "Does not serve pincode 560102",
                "Does not support service 'Battery'",
                "At full capacity (1/1 active)",
            ],
        )

        filtered = self.service.find_eligible_partners("REQ-1")
        self.assertNotIn("ineligible_partners", filtered)

    def test_missing_request_is_reported(self) -> None:
        self.repo.get_request.return_value = None
        with self.assertRaises(NotFoundError):
            self.service.find_eligible_partners("REQ-MISSING")


class TestPIIRedaction(unittest.TestCase):
    def test_redacts_all_pii_from_incident_document(self) -> None:
        req = {
            "request_id": "REQ-TEST0001",
            "policy_id": "RSA-101",
            "policy_holder_name": "Aarav Sharma",
            "vehicle_registration": "KA-01-MJ-4821",
            "contact_name": "Aarav Sharma",
            "contact_phone": "+91-9876543210",
            "issue_type": "Battery",
            "pincode": "560102",
            "location_note": "Call Aarav Sharma at +91-9876543210 near HSR BDA for KA-01-MJ-4821",
            "status": "COMPLETED",
            "created_at": "2026-12-09T01:00:00Z",
            "updated_at": "2026-12-09T01:45:00Z",
        }
        history = [
            {
                "new_status": "COMPLETED",
                "note": "Jumpstarted KA-01-MJ-4821 for Aarav Sharma (policy RSA-101, email aarav@example.com); alternator 14.1V.",
            }
        ]
        title, doc_text, meta = build_redacted_incident_document(req, history)
        combined = f"{title}\n{doc_text}\n{meta}"
        for forbidden in ["Aarav Sharma", "9876543210", "KA-01-MJ-4821", "RSA-101", "aarav@example.com"]:
            self.assertNotIn(forbidden, combined)
        self.assertIn("Battery", combined)
        self.assertIn("560102", combined)
        self.assertIn("14.1V", combined)

    def test_outbox_payload_contains_no_pii(self) -> None:
        payload = build_non_pii_outbox_payload(
            event_type="REQUEST_CREATED",
            request_record={
                "request_id": "REQ-1",
                "policy_id": "RSA-101",
                "contact_name": "Secret Name",
                "contact_phone": "+91-9999999999",
                "vehicle_registration": "KA-01-ZZ-9999",
                "issue_type": "Tyre",
                "pincode": "560034",
                "status": "OPEN",
                "assigned_partner_id": None,
                "version": 1,
                "updated_at": "2026-12-09T02:00:00Z",
            },
            actor="customer:Secret Name",
        )
        serialized = str(payload)
        for forbidden in ["Secret Name", "9999999999", "KA-01-ZZ-9999", "RSA-101"]:
            self.assertNotIn(forbidden, serialized)
        self.assertEqual(payload["actor_role"], "customer")


class TestChunkingAndEmbeddings(unittest.TestCase):
    def test_frontmatter_and_chunking(self) -> None:
        md = "---\nsource_type: SOP\nsource_id: SOP-X\n---\n\nPara one.\n\nPara two."
        fm, body = parse_markdown_frontmatter(md)
        self.assertEqual(fm["source_id"], "SOP-X")
        chunks = chunk_text(title="Test", text=body, metadata={"source_id": "SOP-X"}, max_chars=200)
        self.assertEqual(len(chunks), 1)
        self.assertEqual(len(chunks[0].content_hash), 64)

    def test_deterministic_hash_embeddings_similarity(self) -> None:
        emb = DeterministicHashEmbeddingProvider(dimensions=384)
        v1, v2, v3 = emb.embed_texts(
            [
                "battery jumpstart dead 12V basement parking",
                "12V dead battery basement jumpstart procedure",
                "flatbed towing AWD electric vehicle accident",
            ]
        )
        self.assertEqual(len(v1), 384)
        sim_close = sum(a * b for a, b in zip(v1, v2))
        sim_far = sum(a * b for a, b in zip(v1, v3))
        self.assertGreater(sim_close, sim_far)


class TestSqliteMigrationHelpers(unittest.TestCase):
    def test_bool_timestamp_and_fk_validation(self) -> None:
        self.assertTrue(convert_sqlite_bool(1))
        self.assertFalse(convert_sqlite_bool(0))
        dt = parse_sqlite_timestamp("2026-12-09T01:02:03Z")
        self.assertEqual(dt.year, 2026)

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "legacy.db"
            conn = sqlite3.connect(str(db_path))
            conn.executescript(
                """
                CREATE TABLE policies (policy_id TEXT PRIMARY KEY, holder_name TEXT, status TEXT, has_rsa_coverage INTEGER, created_at TEXT);
                CREATE TABLE service_partners (partner_id TEXT PRIMARY KEY, name TEXT, contact_phone TEXT, status TEXT, capacity INTEGER, created_at TEXT);
                CREATE TABLE partner_pincodes (partner_id TEXT, pincode TEXT);
                CREATE TABLE partner_services (partner_id TEXT, service_type TEXT);
                CREATE TABLE assistance_requests (
                    request_id TEXT PRIMARY KEY, policy_id TEXT, vehicle_registration TEXT, contact_name TEXT,
                    contact_phone TEXT, issue_type TEXT, pincode TEXT, location_note TEXT, status TEXT,
                    assigned_partner_id TEXT, version INTEGER, created_at TEXT, updated_at TEXT
                );
                CREATE TABLE request_status_history (id INTEGER PRIMARY KEY, request_id TEXT, previous_status TEXT, new_status TEXT, changed_by TEXT, note TEXT, changed_at TEXT);
                CREATE TABLE idempotency_keys (idempotency_key TEXT PRIMARY KEY, request_hash TEXT, request_id TEXT, created_at TEXT);

                INSERT INTO policies VALUES ('RSA-101', 'Aarav', 'ACTIVE', 1, '2026-12-09T00:00:00Z');
                INSERT INTO assistance_requests VALUES (
                    'REQ-BAD', 'MISSING-POL', 'KA-01-AA-1111', 'Aarav', '9876543210',
                    'Battery', '560102', '', 'OPEN', NULL, 1, '2026-12-09T00:00:00Z', '2026-12-09T00:00:00Z'
                );
                """
            )
            conn.commit()
            conn.close()

            snap = read_sqlite_snapshot(db_path)
            violations = validate_snapshot_referential_integrity(snap)
            self.assertEqual(len(violations), 1)
            self.assertIn("MISSING-POL", violations[0])


if __name__ == "__main__":
    unittest.main()
