from __future__ import annotations

import unittest
from pydantic import ValidationError

from app.domain.models import CreateAssistanceRequestInput, IssueType


class TestInputValidation(unittest.TestCase):
    def test_valid_payload_is_normalized(self) -> None:
        model = CreateAssistanceRequestInput(
            policy_id="  rsa-101 ",
            vehicle_registration=" ka 01  ab 1234 ",
            contact_name="  Aarav Sharma ",
            contact_phone=" +91 98765-43210 ",
            issue_type="battery",
            pincode=560102,
            location_note=" Near HSR BDA ",
        )
        self.assertEqual(model.policy_id, "RSA-101")
        self.assertEqual(model.vehicle_registration, "KA-01-AB-1234")
        self.assertEqual(model.contact_name, "Aarav Sharma")
        self.assertEqual(model.issue_type, IssueType.BATTERY)
        self.assertEqual(model.pincode, "560102")
        self.assertEqual(model.location_note, "Near HSR BDA")

    def test_invalid_pincodes_rejected(self) -> None:
        for bad_pin in ("056102", "56010", "5601021", "56010A", ""):
            with self.subTest(pincode=bad_pin):
                with self.assertRaises(ValidationError):
                    CreateAssistanceRequestInput(
                        policy_id="RSA-101",
                        vehicle_registration="KA-01-AB-1234",
                        contact_phone="+91-9876543210",
                        issue_type="Battery",
                        pincode=bad_pin,
                    )

    def test_invalid_issue_type_rejected(self) -> None:
        with self.assertRaises(ValidationError):
            CreateAssistanceRequestInput(
                policy_id="RSA-101",
                vehicle_registration="KA-01-AB-1234",
                contact_phone="+91-9876543210",
                issue_type="CarWash",
                pincode="560102",
            )

    def test_invalid_phone_and_vehicle_rejected(self) -> None:
        with self.assertRaises(ValidationError):
            CreateAssistanceRequestInput(
                policy_id="RSA-101",
                vehicle_registration="KA-01-AB-1234",
                contact_phone="12345",
                issue_type="Battery",
                pincode="560102",
            )
        with self.assertRaises(ValidationError):
            CreateAssistanceRequestInput(
                policy_id="RSA-101",
                vehicle_registration="KA@01",
                contact_phone="+91-9876543210",
                issue_type="Battery",
                pincode="560102",
            )

    def test_extra_fields_forbidden(self) -> None:
        with self.assertRaises(ValidationError):
            CreateAssistanceRequestInput(
                policy_id="RSA-101",
                vehicle_registration="KA-01-AB-1234",
                contact_phone="+91-9876543210",
                issue_type="Battery",
                pincode="560102",
                unexpected_field="boom",
            )


if __name__ == "__main__":
    unittest.main()
