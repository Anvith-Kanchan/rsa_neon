from __future__ import annotations

import json
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from werkzeug.test import Client

from app.api.routes import create_app


class TestConcurrencyAndIdempotency(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tmpdir.name) / "concurrent_rsa.db")
        self.app = create_app(db_path=self.db_path)

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def _new_client(self) -> Client:
        return Client(self.app)

    def test_idempotent_replay_conflict_and_non_poisoning_on_rejection(self) -> None:
        client = self._new_client()
        base_payload = {
            "policy_id": "RSA-101",
            "vehicle_registration": "KA-01-AB-1234",
            "contact_name": "Aarav Sharma",
            "contact_phone": "+91-9876543210",
            "issue_type": "Battery",
            "pincode": "560102",
            "location_note": "Near HSR BDA",
        }
        headers = {
            "Content-Type": "application/json",
            "Idempotency-Key": "idem-key-001",
        }

        # Rejected policy should NOT poison the idempotency key
        rejected = client.post(
            "/api/v1/requests",
            data=json.dumps({**base_payload, "policy_id": "BASIC-202"}),
            headers=headers,
        )
        self.assertEqual(rejected.status_code, 422)

        # 1st accepted submission with same key -> 201 Created
        first = client.post("/api/v1/requests", data=json.dumps(base_payload), headers=headers)
        self.assertEqual(first.status_code, 201)
        first_body = first.get_json()
        self.assertFalse(first_body["idempotent_replay"])
        req_id = first_body["request"]["request_id"]

        # 2nd submission with same key and canonically equivalent payload -> 200 Replay
        equivalent_payload = {
            **base_payload,
            "policy_id": "  rsa-101 ",
            "vehicle_registration": "ka 01 ab 1234",
            "issue_type": "battery",
        }
        second = client.post(
            "/api/v1/requests", data=json.dumps(equivalent_payload), headers=headers
        )
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.headers.get("X-Idempotent-Replay"), "true")
        second_body = second.get_json()
        self.assertTrue(second_body["idempotent_replay"])
        self.assertEqual(second_body["request"]["request_id"], req_id)

        # 3rd submission with same key but DIFFERENT payload -> 409 Conflict
        mutated_payload = {**base_payload, "issue_type": "Towing"}
        conflict = client.post(
            "/api/v1/requests", data=json.dumps(mutated_payload), headers=headers
        )
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(conflict.get_json()["error"]["code"], "IDEMPOTENCY_CONFLICT")

        # Empty idempotency key -> 400 Validation error
        empty_key = client.post(
            "/api/v1/requests",
            data=json.dumps(base_payload),
            headers={"Content-Type": "application/json", "Idempotency-Key": "   "},
        )
        self.assertEqual(empty_key.status_code, 400)

        # Database contains strictly 1 request
        all_reqs = client.get("/api/v1/requests").get_json()["requests"]
        self.assertEqual(len(all_reqs), 1)

    def test_concurrent_duplicate_idempotent_submissions_create_one_request(self) -> None:
        workers = 10
        barrier = threading.Barrier(workers)
        payload = {
            "policy_id": "RSA-101",
            "vehicle_registration": "KA-05-XY-9876",
            "contact_name": "Aarav Sharma",
            "contact_phone": "+91-9876543210",
            "issue_type": "Tyre",
            "pincode": "560102",
        }

        def submit_once(_: int):
            client = self._new_client()
            barrier.wait()
            resp = client.post(
                "/api/v1/requests",
                data=json.dumps(payload),
                headers={
                    "Content-Type": "application/json",
                    "Idempotency-Key": "concurrent-key-999",
                },
            )
            return resp.status_code, resp.get_json()

        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(submit_once, range(workers)))

        statuses = [code for code, _ in results]
        request_ids = {body["request"]["request_id"] for _, body in results}

        self.assertEqual(statuses.count(201), 1)
        self.assertEqual(statuses.count(200), workers - 1)
        self.assertEqual(len(request_ids), 1)

        all_reqs = self._new_client().get("/api/v1/requests").get_json()["requests"]
        self.assertEqual(len(all_reqs), 1)

    def test_concurrent_dispatchers_cannot_exceed_partner_capacity_one(self) -> None:
        client = self._new_client()
        num_requests = 10
        req_ids: list[str] = []
        for idx in range(num_requests):
            resp = client.post(
                "/api/v1/requests",
                data=json.dumps(
                    {
                        "policy_id": "RSA-101",
                        "vehicle_registration": f"KA-01-AA-10{idx:02d}",
                        "contact_name": f"Customer {idx}",
                        "contact_phone": "+91-9876543210",
                        "issue_type": "Battery",
                        "pincode": "560102",
                    }
                ),
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(resp.status_code, 201)
            req_ids.append(resp.get_json()["request"]["request_id"])

        barrier = threading.Barrier(num_requests)

        def assign_p01(req_id: str):
            c = self._new_client()
            barrier.wait()
            resp = c.post(
                f"/api/v1/requests/{req_id}/assign",
                data=json.dumps({"partner_id": "P-01", "actor": f"dispatcher:{req_id}"}),
                headers={"Content-Type": "application/json"},
            )
            return resp.status_code, resp.get_json()

        with ThreadPoolExecutor(max_workers=num_requests) as pool:
            results = list(pool.map(assign_p01, req_ids))

        succeeded = [r for r in results if r[0] == 200]
        capacity_conflicts = [
            r for r in results if r[0] == 409 and r[1]["error"]["code"] == "PARTNER_CAPACITY_EXCEEDED"
        ]

        # P-01 has capacity 1 -> strictly 1 succeeds, 9 get PARTNER_CAPACITY_EXCEEDED
        self.assertEqual(len(succeeded), 1)
        self.assertEqual(len(capacity_conflicts), num_requests - 1)

        partners = {p["partner_id"]: p for p in client.get("/api/v1/partners").get_json()["partners"]}
        self.assertEqual(partners["P-01"]["active_assignments"], 1)
        self.assertEqual(partners["P-01"]["available_capacity"], 0)

    def test_concurrent_dispatchers_cannot_exceed_partner_capacity_two(self) -> None:
        client = self._new_client()
        num_requests = 10
        req_ids: list[str] = []
        for idx in range(num_requests):
            resp = client.post(
                "/api/v1/requests",
                data=json.dumps(
                    {
                        "policy_id": "RSA-101",
                        "vehicle_registration": f"KA-03-BB-20{idx:02d}",
                        "contact_name": f"Customer {idx}",
                        "contact_phone": "+91-9876543210",
                        "issue_type": "Lockout",
                        "pincode": "560034",
                    }
                ),
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(resp.status_code, 201)
            req_ids.append(resp.get_json()["request"]["request_id"])

        barrier = threading.Barrier(num_requests)

        def assign_p02(req_id: str):
            c = self._new_client()
            barrier.wait()
            resp = c.post(
                f"/api/v1/requests/{req_id}/assign",
                data=json.dumps({"partner_id": "P-02", "actor": f"dispatcher:{req_id}"}),
                headers={"Content-Type": "application/json"},
            )
            return resp.status_code, resp.get_json()

        with ThreadPoolExecutor(max_workers=num_requests) as pool:
            results = list(pool.map(assign_p02, req_ids))

        succeeded = [r for r in results if r[0] == 200]
        capacity_conflicts = [
            r for r in results if r[0] == 409 and r[1]["error"]["code"] == "PARTNER_CAPACITY_EXCEEDED"
        ]

        # P-02 has capacity 2 -> strictly 2 succeed, 8 get PARTNER_CAPACITY_EXCEEDED
        self.assertEqual(len(succeeded), 2)
        self.assertEqual(len(capacity_conflicts), num_requests - 2)

        partners = {p["partner_id"]: p for p in client.get("/api/v1/partners").get_json()["partners"]}
        self.assertEqual(partners["P-02"]["active_assignments"], 2)
        self.assertEqual(partners["P-02"]["available_capacity"], 0)

    def test_concurrent_double_assignment_of_same_request_rejected(self) -> None:
        client = self._new_client()
        req = client.post(
            "/api/v1/requests",
            data=json.dumps(
                {
                    "policy_id": "RSA-101",
                    "vehicle_registration": "KA-01-CC-7777",
                    "contact_name": "Aarav Sharma",
                    "contact_phone": "+91-9876543210",
                    "issue_type": "Towing",
                    "pincode": "560102",
                }
            ),
            headers={"Content-Type": "application/json"},
        ).get_json()["request"]

        barrier = threading.Barrier(2)

        def assign_partner(partner_id: str):
            c = self._new_client()
            barrier.wait()
            resp = c.post(
                f"/api/v1/requests/{req['request_id']}/assign",
                data=json.dumps({"partner_id": partner_id, "actor": f"dispatcher:{partner_id}"}),
                headers={"Content-Type": "application/json"},
            )
            return resp.status_code, resp.get_json()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(assign_partner, ["P-01", "P-03"]))

        codes = sorted(code for code, _ in results)
        self.assertEqual(codes, [200, 409])

        partners = {p["partner_id"]: p for p in client.get("/api/v1/partners").get_json()["partners"]}
        total_active = partners["P-01"]["active_assignments"] + partners["P-03"]["active_assignments"]
        self.assertEqual(total_active, 1)

    def test_concurrent_assign_and_cancel_leaves_consistent_capacity(self) -> None:
        client = self._new_client()
        req = client.post(
            "/api/v1/requests",
            data=json.dumps(
                {
                    "policy_id": "RSA-101",
                    "vehicle_registration": "KA-01-DD-8888",
                    "contact_name": "Aarav Sharma",
                    "contact_phone": "+91-9876543210",
                    "issue_type": "Battery",
                    "pincode": "560102",
                }
            ),
            headers={"Content-Type": "application/json"},
        ).get_json()["request"]

        barrier = threading.Barrier(2)

        def do_assign():
            c = self._new_client()
            barrier.wait()
            return c.post(
                f"/api/v1/requests/{req['request_id']}/assign",
                data=json.dumps({"partner_id": "P-01", "actor": "dispatcher:race"}),
                headers={"Content-Type": "application/json"},
            ).status_code

        def do_cancel():
            c = self._new_client()
            barrier.wait()
            return c.post(
                f"/api/v1/requests/{req['request_id']}/cancel",
                data=json.dumps({"actor": "customer:race", "reason": "Resolved"}),
                headers={"Content-Type": "application/json"},
            ).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(do_assign)
            f2 = pool.submit(do_cancel)
            assign_code, cancel_code = f1.result(), f2.result()

        # Either cancel ran first (cancel=200, assign=409) OR assign ran first then cancel ran on ASSIGNED (both 200).
        # In BOTH orders, final state MUST be CANCELLED and P-01 active_assignments MUST be 0.
        self.assertIn((assign_code, cancel_code), {(409, 200), (200, 200)})
        final_req = client.get(f"/api/v1/requests/{req['request_id']}").get_json()["request"]
        self.assertEqual(final_req["status"], "CANCELLED")
        partners = {p["partner_id"]: p for p in client.get("/api/v1/partners").get_json()["partners"]}
        self.assertEqual(partners["P-01"]["active_assignments"], 0)
        self.assertEqual(partners["P-01"]["available_capacity"], 1)


if __name__ == "__main__":
    unittest.main()
