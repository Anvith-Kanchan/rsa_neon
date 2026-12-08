from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from werkzeug.test import Client

from app.api.routes import create_app


class TestApiAndBusinessRules(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tmpdir.name) / "test_rsa.db")
        self.app = create_app(db_path=self.db_path)
        self.client = Client(self.app)

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def _create_valid_request(
        self,
        *,
        policy_id: str = "RSA-101",
        vehicle: str = "KA-01-AB-1234",
        issue_type: str = "Battery",
        pincode: str = "560102",
        idempotency_key: str | None = None,
    ):
        headers = {"Content-Type": "application/json"}
        if idempotency_key is not None:
            headers["Idempotency-Key"] = idempotency_key
        payload = {
            "policy_id": policy_id,
            "vehicle_registration": vehicle,
            "contact_name": "Aarav Sharma",
            "contact_phone": "+91-9876543210",
            "issue_type": issue_type,
            "pincode": pincode,
            "location_note": "HSR Sector 2",
        }
        return self.client.post("/api/v1/requests", data=json.dumps(payload), headers=headers)

    def test_health_and_seed_data(self) -> None:
        health = self.client.get("/api/v1/health")
        self.assertEqual(health.status_code, 200)
        self.assertEqual(health.get_json()["status"], "ok")

        policies_resp = self.client.get("/api/v1/policies")
        self.assertEqual(policies_resp.status_code, 200)
        policies = {p["policy_id"]: p for p in policies_resp.get_json()["policies"]}
        self.assertEqual(set(policies.keys()), {"RSA-101", "BASIC-202", "EXPIRED-303"})
        self.assertTrue(policies["RSA-101"]["eligible_for_rsa"])
        self.assertFalse(policies["BASIC-202"]["eligible_for_rsa"])
        self.assertFalse(policies["EXPIRED-303"]["eligible_for_rsa"])

        partners_resp = self.client.get("/api/v1/partners")
        self.assertEqual(partners_resp.status_code, 200)
        partners = {p["partner_id"]: p for p in partners_resp.get_json()["partners"]}
        self.assertEqual(set(partners.keys()), {"P-01", "P-02", "P-03"})
        self.assertEqual(partners["P-01"]["capacity"], 1)
        self.assertEqual(partners["P-02"]["capacity"], 2)
        self.assertEqual(partners["P-03"]["capacity"], 1)

    def test_policy_eligibility_rules(self) -> None:
        ok = self._create_valid_request(policy_id="RSA-101")
        self.assertEqual(ok.status_code, 201)
        body = ok.get_json()
        self.assertTrue(body["accepted"])
        self.assertEqual(body["request"]["status"], "OPEN")

        basic = self._create_valid_request(policy_id="BASIC-202")
        self.assertEqual(basic.status_code, 422)
        self.assertEqual(basic.get_json()["error"]["code"], "POLICY_NO_RSA_COVERAGE")

        expired = self._create_valid_request(policy_id="EXPIRED-303")
        self.assertEqual(expired.status_code, 422)
        self.assertEqual(expired.get_json()["error"]["code"], "POLICY_INACTIVE")

        missing = self._create_valid_request(policy_id="UNKNOWN-999")
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(missing.get_json()["error"]["code"], "POLICY_NOT_FOUND")

        all_reqs = self.client.get("/api/v1/requests").get_json()["requests"]
        self.assertEqual(len(all_reqs), 1)

    def test_partner_eligibility_matching_and_rejection_reasons(self) -> None:
        req_tow = self._create_valid_request(issue_type="Towing", pincode="560102").get_json()["request"]
        elig_resp = self.client.get(
            f"/api/v1/requests/{req_tow['request_id']}/eligible-partners?include_ineligible=true"
        )
        self.assertEqual(elig_resp.status_code, 200)
        elig_data = elig_resp.get_json()
        self.assertEqual([p["partner_id"] for p in elig_data["eligible_partners"]], ["P-01", "P-03"])
        self.assertEqual([p["partner_id"] for p in elig_data["ineligible_partners"]], ["P-02"])

        bad_pin = self.client.post(
            f"/api/v1/requests/{req_tow['request_id']}/assign",
            data=json.dumps({"partner_id": "P-02"}),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(bad_pin.status_code, 422)
        self.assertEqual(bad_pin.get_json()["error"]["code"], "PARTNER_PINCODE_MISMATCH")

        req_bat = self._create_valid_request(issue_type="Battery", pincode="560102").get_json()["request"]
        bad_svc = self.client.post(
            f"/api/v1/requests/{req_bat['request_id']}/assign",
            data=json.dumps({"partner_id": "P-03"}),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(bad_svc.status_code, 422)
        self.assertEqual(bad_svc.get_json()["error"]["code"], "PARTNER_SERVICE_UNSUPPORTED")

        unknown_partner = self.client.post(
            f"/api/v1/requests/{req_bat['request_id']}/assign",
            data=json.dumps({"partner_id": "P-99"}),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(unknown_partner.status_code, 404)
        self.assertEqual(unknown_partner.get_json()["error"]["code"], "PARTNER_NOT_FOUND")

    def test_full_lifecycle_audit_history_and_capacity_release(self) -> None:
        r1 = self._create_valid_request(issue_type="Battery", pincode="560102").get_json()["request"]
        r2 = self._create_valid_request(issue_type="Tyre", pincode="560103").get_json()["request"]

        # Assign P-01 (capacity 1) to r1
        a1 = self.client.post(
            f"/api/v1/requests/{r1['request_id']}/assign",
            data=json.dumps({"partner_id": "P-01", "actor": "dispatcher:d1"}),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(a1.status_code, 200)
        self.assertEqual(a1.get_json()["request"]["status"], "ASSIGNED")

        # P-01 at capacity (1/1) -> r2 assignment fails with 409
        a2_fail = self.client.post(
            f"/api/v1/requests/{r2['request_id']}/assign",
            data=json.dumps({"partner_id": "P-01"}),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(a2_fail.status_code, 409)
        self.assertEqual(a2_fail.get_json()["error"]["code"], "PARTNER_CAPACITY_EXCEEDED")

        # Invalid skip ASSIGNED -> ARRIVED rejected
        skip = self.client.patch(
            f"/api/v1/requests/{r1['request_id']}/status",
            data=json.dumps({"status": "ARRIVED"}),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(skip.status_code, 409)

        # Valid progression: ASSIGNED -> EN_ROUTE -> ARRIVED -> COMPLETED
        for nxt in ("EN_ROUTE", "ARRIVED", "COMPLETED"):
            upd = self.client.patch(
                f"/api/v1/requests/{r1['request_id']}/status",
                data=json.dumps({"status": nxt, "actor": "dispatcher:d1", "note": f"Moved to {nxt}"}),
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(upd.status_code, 200)
            self.assertEqual(upd.get_json()["request"]["status"], nxt)

            cancel_blocked = self.client.post(
                f"/api/v1/requests/{r1['request_id']}/cancel",
                data=json.dumps({"actor": "customer"}),
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(cancel_blocked.status_code, 409)

        # Reopening COMPLETED rejected
        reopen = self.client.patch(
            f"/api/v1/requests/{r1['request_id']}/status",
            data=json.dumps({"status": "OPEN"}),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(reopen.status_code, 409)
        self.assertEqual(reopen.get_json()["error"]["code"], "TERMINAL_STATE_IMMUTABLE")

        # Complete audit trail on r1
        hist_resp = self.client.get(f"/api/v1/requests/{r1['request_id']}/history")
        self.assertEqual(hist_resp.status_code, 200)
        history = hist_resp.get_json()["history"]
        transitions = [(h["previous_status"], h["new_status"]) for h in history]
        self.assertEqual(
            transitions,
            [
                (None, "OPEN"),
                ("OPEN", "ASSIGNED"),
                ("ASSIGNED", "EN_ROUTE"),
                ("EN_ROUTE", "ARRIVED"),
                ("ARRIVED", "COMPLETED"),
            ],
        )
        for entry in history:
            self.assertTrue(entry["changed_at"].endswith("Z"))

        # Capacity automatically released after COMPLETED -> P-01 assignable to r2
        a2_ok = self.client.post(
            f"/api/v1/requests/{r2['request_id']}/assign",
            data=json.dumps({"partner_id": "P-01"}),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(a2_ok.status_code, 200)

        # Cancelling ASSIGNED request releases P-01 capacity immediately
        cancel_r2 = self.client.post(
            f"/api/v1/requests/{r2['request_id']}/cancel",
            data=json.dumps({"actor": "customer", "reason": "No longer needed"}),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(cancel_r2.status_code, 200)
        self.assertEqual(cancel_r2.get_json()["request"]["status"], "CANCELLED")

        # Reopening CANCELLED rejected
        reopen_cancelled = self.client.patch(
            f"/api/v1/requests/{r2['request_id']}/status",
            data=json.dumps({"status": "OPEN"}),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(reopen_cancelled.status_code, 409)
        self.assertEqual(reopen_cancelled.get_json()["error"]["code"], "TERMINAL_STATE_IMMUTABLE")

        partners = {p["partner_id"]: p for p in self.client.get("/api/v1/partners").get_json()["partners"]}
        self.assertEqual(partners["P-01"]["available_capacity"], 1)
        self.assertEqual(partners["P-01"]["active_assignments"], 0)

    def test_cancel_open_request_and_filter_queries(self) -> None:
        r1 = self._create_valid_request(issue_type="Battery", pincode="560102").get_json()["request"]
        r2 = self._create_valid_request(issue_type="Lockout", pincode="560034").get_json()["request"]

        cancel_r1 = self.client.post(
            f"/api/v1/requests/{r1['request_id']}/cancel",
            data=json.dumps({"actor": "customer", "reason": "Battery jumpstarted by neighbour"}),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(cancel_r1.status_code, 200)
        self.assertEqual(cancel_r1.get_json()["request"]["status"], "CANCELLED")

        # Filter by status=OPEN returns only r2
        open_list = self.client.get("/api/v1/requests?status=OPEN").get_json()["requests"]
        self.assertEqual([r["request_id"] for r in open_list], [r2["request_id"]])

        # Filter by pincode=560034 & issue_type=Lockout returns only r2
        filtered = self.client.get("/api/v1/requests?pincode=560034&issue_type=Lockout").get_json()["requests"]
        self.assertEqual([r["request_id"] for r in filtered], [r2["request_id"]])

        # Invalid status filter returns 400
        self.assertEqual(self.client.get("/api/v1/requests?status=BOGUS").status_code, 400)

    def test_direct_status_patch_to_assigned_rejected(self) -> None:
        r = self._create_valid_request().get_json()["request"]
        resp = self.client.patch(
            f"/api/v1/requests/{r['request_id']}/status",
            data=json.dumps({"status": "ASSIGNED"}),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.get_json()["error"]["code"], "ASSIGNMENT_REQUIRED")

    def test_persistence_across_restart(self) -> None:
        created = self._create_valid_request().get_json()["request"]
        restarted_app = create_app(db_path=self.db_path)
        restarted_client = Client(restarted_app)

        fetched = restarted_client.get(f"/api/v1/requests/{created['request_id']}")
        self.assertEqual(fetched.status_code, 200)
        self.assertEqual(fetched.get_json()["request"]["request_id"], created["request_id"])
        self.assertEqual(len(fetched.get_json()["request"]["status_history"]), 1)

    def test_http_error_handling_static_assets_and_reset_guard(self) -> None:
        bad_json = self.client.post(
            "/api/v1/requests",
            data="{not-json",
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(bad_json.status_code, 400)

        oversized = self.client.post(
            "/api/v1/requests",
            data="x" * (65 * 1024),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(oversized.status_code, 413)

        bad_method = self.client.delete("/api/v1/requests")
        self.assertEqual(bad_method.status_code, 405)

        idx = self.client.get("/")
        self.assertEqual(idx.status_code, 200)
        self.assertIn(b"ACKO Roadside Assist", idx.data)
        self.assertEqual(self.client.get("/static/styles.css").status_code, 200)
        self.assertEqual(self.client.get("/static/app.js").status_code, 200)
        self.assertEqual(self.client.get("/static/..%2Fconfig.py").status_code, 404)

        locked_app = create_app(db_path=self.db_path, allow_demo_reset=False)
        locked_client = Client(locked_app)
        resp = locked_client.post("/api/v1/admin/reset", data="{}", headers={"Content-Type": "application/json"})
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(resp.get_json()["error"]["code"], "DEMO_RESET_DISABLED")


if __name__ == "__main__":
    unittest.main()
