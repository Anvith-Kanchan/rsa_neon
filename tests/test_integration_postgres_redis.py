from __future__ import annotations

import json
import threading
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from dataclasses import replace
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from pathlib import Path

from sqlalchemy import text
from werkzeug.datastructures import Headers
from werkzeug.test import Client

from app.api.http_app import create_app
from app.config import Settings
from app.database import Database
from app.infrastructure.embeddings.provider import DeterministicHashEmbeddingProvider
from app.infrastructure.llm.provider import NullLLMProvider
from app.infrastructure.redis.client import RedisRuntime
from app.seed import reset_to_seed_data
from app.workers.event_consumer import EventConsumerWorker
from app.workers.outbox_publisher import OutboxPublisherWorker
from scripts.migrate_sqlite_to_postgres import migrate_sqlite_to_postgres

REPO_ROOT = Path(__file__).resolve().parent.parent


class AuthenticatedClient(Client):
    """Werkzeug test client that attaches a Bearer token to every request."""

    def __init__(self, application, token: str) -> None:
        super().__init__(application)
        self._bearer_token = token

    def open(self, *args, **kwargs):
        headers = Headers(kwargs.get("headers"))
        headers.setdefault("Authorization", f"Bearer {self._bearer_token}")
        kwargs["headers"] = headers
        return super().open(*args, **kwargs)


def _test_env_ready() -> tuple[bool, str]:
    db_url = os.getenv("TEST_DATABASE_URL", "")
    redis_url = os.getenv("TEST_REDIS_URL", "")
    if not db_url:
        return False, "Set TEST_DATABASE_URL (and optionally TEST_REDIS_URL) to run PostgreSQL+Redis integration tests."
    try:
        db = Database(db_url)
        ok = db.ping() and db.has_pgvector()
        db.close()
        if not ok:
            return False, "PostgreSQL with pgvector extension is not reachable at TEST_DATABASE_URL."
    except Exception as exc:
        return False, f"PostgreSQL connection failed: {exc}"
    if redis_url:
        rt = RedisRuntime(redis_url)
        ok_r = rt.ping()
        rt.close()
        if not ok_r:
            return False, "Redis is not reachable at TEST_REDIS_URL."
    return True, ""


_READY, _SKIP_REASON = _test_env_ready()


@unittest.skipUnless(_READY, _SKIP_REASON)
class TestFullStackPostgresPgvectorRedis(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.db_url = os.environ["TEST_DATABASE_URL"]
        cls.redis_url = os.getenv("TEST_REDIS_URL", "redis://localhost:6379/1")
        cls.settings = Settings.from_env(
            database_url_override=cls.db_url,
            redis_url_override=cls.redis_url,
            allow_demo_reset_override=True,
            embedding_provider_override="hash",
            llm_provider_override="none",
        )
        cls.db = Database(cls.db_url)
        cls.redis = RedisRuntime(
            cls.redis_url,
            event_stream="rsa:test:events:v1",
            dlq_stream="rsa:test:events:dlq",
            consumer_group="rsa-test-workers",
        )
        cls.embedder = DeterministicHashEmbeddingProvider(dimensions=cls.settings.embedding_dimensions)
        cls.llm = NullLLMProvider()
        cls.app = create_app(
            settings=cls.settings,
            db=cls.db,
            redis_runtime=cls.redis,
            embedding_provider=cls.embedder,
            llm_provider=cls.llm,
        )
        cls.client = cls._client_for_role("admin")

    @classmethod
    def _client_for_role(cls, role: str) -> Client:
        entry = next((item for item in cls.settings.api_tokens if item["role"] == role), None)
        if entry is None:
            raise RuntimeError(f"CI/local API_TOKENS_JSON must configure a {role} token.")
        client = AuthenticatedClient(cls.app, entry["token"])
        return client

    @classmethod
    def tearDownClass(cls) -> None:
        cls.redis.close()
        cls.db.close()

    def setUp(self) -> None:
        reset_to_seed_data(self.db, clear_knowledge_incidents=True)
        with self.db.write_transaction() as conn:
            conn.execute(text("DELETE FROM knowledge_chunks"))
        try:
            self.redis.client.flushdb()
        except Exception:
            pass

    def _create_sample(self, *, policy_id="RSA-101", issue_type="Battery", pincode="560102", idem_key=None, note="HSR basement dead battery"):
        headers = {"Idempotency-Key": idem_key} if idem_key else {}
        return self.client.post(
            "/api/v1/requests",
            headers=headers,
            json={
                "policy_id": policy_id,
                "vehicle_registration": "KA-01-MJ-4821",
                "contact_name": "Aarav Sharma",
                "contact_phone": "+91-9876543210",
                "issue_type": issue_type,
                "pincode": pincode,
                "location_note": note,
            },
        )


    def test_sse_replay_gap_is_reported_when_stream_history_was_trimmed(self) -> None:
        original = self.redis.get_stream_bounds
        self.redis.get_stream_bounds = lambda: {"oldest_id": "10-0", "newest_id": "12-0"}
        try:
            frames = list(self.app._iter_sse_events("2-0", 0))
        finally:
            self.redis.get_stream_bounds = original
        self.assertTrue(any("event: replay_gap" in frame for frame in frames))
        self.assertTrue(any("oldest_available_id" in frame for frame in frames))

    def test_sse_connection_limit_is_bounded_and_released(self) -> None:
        original_slots = self.app._sse_slots
        self.app._sse_slots = type(original_slots)(0)
        try:
            limited = self.client.get("/api/v1/events/stream")
            self.assertEqual(limited.status_code, 503)
            self.assertEqual(limited.headers["Retry-After"], "5")
            self.assertEqual(limited.get_json()["error"]["code"], "SSE_CAPACITY_EXCEEDED")
        finally:
            self.app._sse_slots = original_slots

        response = self.client.get("/api/v1/events/stream?max_events=0")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(self.app._sse_slots.acquire(blocking=False))
        self.app._sse_slots.release()

    def test_events_recent_and_sse_reject_malformed_or_excessive_limits(self) -> None:
        for query in ("?limit=abc", "?limit=0", "?limit=51"):
            response = self.client.get("/api/v1/events/recent" + query)
            self.assertEqual(response.status_code, 400, query)
        for query in ("?max_events=abc", "?max_events=-1", "?max_events=1001"):
            response = self.client.get("/api/v1/events/stream" + query)
            self.assertEqual(response.status_code, 400, query)
        self.assertTrue(self.app._sse_slots.acquire(blocking=False))
        self.app._sse_slots.release()

    def test_sse_slow_clients_hold_bounded_slots_and_disconnects_release_them(self) -> None:
        from werkzeug.wrappers import Request

        # Isolate this capacity test from any deliberately interrupted streams in other tests.
        self.app._sse_slots = threading.BoundedSemaphore(12)

        def open_stream():
            return self.app.events_stream(Request.from_values(path="/api/v1/events/stream"))

        early = open_stream()
        self.assertEqual(early.status_code, 200)
        early.close()
        self.assertTrue(self.app._sse_slots.acquire(blocking=False))
        self.app._sse_slots.release()

        open_responses = []
        try:
            for index in range(12):
                response = open_stream()
                self.assertEqual(response.status_code, 200, f"connection {index + 1} rejected unexpectedly")
                next(iter(response.response))
                open_responses.append(response)
            overloaded = open_stream()
            self.assertEqual(overloaded.status_code, 503)
            self.assertEqual(overloaded.headers["Retry-After"], "5")
            open_responses[0].close()
            recovered = open_stream()
            self.assertEqual(recovered.status_code, 200)
            recovered.close()
        finally:
            for response in open_responses:
                response.close()

    def test_concurrent_demo_analytics_reads_remain_available(self) -> None:
        def read_dashboard(_index: int) -> int:
            response = self._client_for_role("admin").get("/api/v1/analytics/demo")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.get_json()["source"], "synthetic_demo")
            return response.status_code

        with ThreadPoolExecutor(max_workers=12) as pool:
            statuses = list(pool.map(read_dashboard, range(24)))
        self.assertEqual(statuses, [200] * 24)

    def test_knowledge_source_detail_returns_exact_indexed_chunks(self) -> None:
        text_value = "Approved lockout SOP: verify customer identity before dispatch."
        vector = self.embedder.embed_texts([f"Lockout procedure\\n{text_value}"])[0]
        with self.db.write_transaction() as conn:
            self.app.intelligence.knowledge_repo.upsert_source_chunks(
                conn,
                source_type="SOP",
                source_id="TEST-LOCKOUT-SOP",
                embedding_model=self.embedder.model_name,
                chunks=[{
                    "title": "Lockout procedure",
                    "content": text_value,
                    "content_hash": "test-lockout-content-hash",
                    "metadata": {"issue_type": "Lockout", "source_id": "TEST-LOCKOUT-SOP"},
                    "embedding": vector,
                }],
            )
        response = self.client.get(
            "/api/v1/intelligence/sources/TEST-LOCKOUT-SOP?source_type=SOP"
        )
        self.assertEqual(response.status_code, 200)
        source = response.get_json()["source"]
        self.assertEqual(source["source_type"], "SOP")
        self.assertEqual(source["chunks"][0]["content"], text_value)
        self.assertEqual(source["source_version"], 1)

    def test_incident_detail_and_comparison_are_redacted_and_deterministic(self) -> None:
        first = self._create_sample(issue_type="Battery", pincode="560102", note="dead battery clicking relay")
        second = self._create_sample(issue_type="Battery", pincode="560103", note="dead battery clicking relay")
        first_id = first.get_json()["request"]["request_id"]
        second_id = second.get_json()["request"]["request_id"]

        detail = self.client.get(f"/api/v1/intelligence/incidents/{first_id}")
        self.assertEqual(detail.status_code, 200)
        incident = detail.get_json()["incident"]
        self.assertTrue(incident["redacted"])
        self.assertEqual(incident["issue_type"], "Battery")
        self.assertNotIn("+91-9876543210", incident["redacted_summary"])
        self.assertNotIn("KA-01-MJ-4821", incident["redacted_summary"])
        self.assertTrue(all("note" not in item and "changed_by" not in item for item in incident["history"]))

        comparison = self.client.post(
            "/api/v1/intelligence/compare",
            json={"incident_ids": [first_id, second_id]},
        )
        self.assertEqual(comparison.status_code, 200)
        payload = comparison.get_json()
        self.assertEqual(payload["count"], 2)
        self.assertEqual(payload["common_attributes"]["issue_type"], "Battery")
        self.assertEqual(payload["comparison_basis"].startswith("Exact structured-field equality"), True)

        customer = self._client_for_role("customer")
        self.assertEqual(customer.get(f"/api/v1/intelligence/incidents/{first_id}").status_code, 403)

    def test_analytics_endpoints_are_role_scoped_and_postgres_backed(self) -> None:
        anonymous = Client(self.app)
        self.assertEqual(anonymous.get("/api/v1/analytics/overview").status_code, 401)
        customer = self._client_for_role("customer")
        self.assertEqual(customer.get("/api/v1/analytics/overview").status_code, 403)

        overview = self.client.get("/api/v1/analytics/overview")
        self.assertEqual(overview.status_code, 200)
        self.assertEqual(overview.get_json()["source"], "postgresql")
        self.assertEqual(overview.get_json()["open_requests"], 0)

        trends = self.client.get("/api/v1/analytics/demand/trends?granularity=daily")
        self.assertEqual(trends.status_code, 200)
        self.assertEqual(trends.get_json()["items"], [])

        pincodes = self.client.get("/api/v1/analytics/demand/pincodes")
        self.assertEqual(pincodes.status_code, 200)
        self.assertEqual(pincodes.get_json()["items"], [])

        issues = self.client.get("/api/v1/analytics/demand/issues")
        self.assertEqual(issues.status_code, 200)
        self.assertEqual(issues.get_json()["items"], [])

        coverage = self.client.get("/api/v1/analytics/coverage")
        self.assertEqual(coverage.status_code, 200)
        self.assertEqual(coverage.get_json()["items"], [])

        coverage = self.client.get("/api/v1/analytics/coverage")
        self.assertEqual(coverage.status_code, 200)
        self.assertEqual(coverage.get_json()["items"], [])

        workload = self.client.get("/api/v1/analytics/partners/workload")
        self.assertEqual(workload.status_code, 200)
        self.assertEqual(workload.get_json()["count"], 3)
        self.assertTrue(all(item["historical_utilisation"] is None for item in workload.get_json()["items"]))

        forecast = self.client.get("/api/v1/analytics/forecast")
        self.assertEqual(forecast.status_code, 200)
        self.assertEqual(forecast.get_json()["items"], [])

        invalid = self.client.get("/api/v1/analytics/demand/trends?date_from=not-a-date")
        self.assertEqual(invalid.status_code, 400)
        invalid_pincode = self.client.get("/api/v1/analytics/demand/pincodes?pincode=000000")
        self.assertEqual(invalid_pincode.status_code, 400)
        valid_pincode = self.client.get("/api/v1/analytics/demand/pincodes?pincode=560102")
        self.assertEqual(valid_pincode.status_code, 200)
        self.assertEqual(invalid.get_json()["error"]["code"], "VALIDATION_ERROR")

    def test_synthetic_analytics_dataset_is_large_isolated_and_forecastable(self) -> None:
        response = self.client.get("/api/v1/analytics/demo")
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual(payload["source"], "synthetic_demo")
        self.assertIn("not live customer", payload["data_label"])
        self.assertEqual(payload["window_days"], 180)
        self.assertGreater(len(payload["trends"]["items"]), 90)
        self.assertGreater(payload["forecast"]["reliable_series"], 0)
        self.assertTrue(all(x["historical_utilisation_percent"] is not None for x in payload["partners"]["items"]))
        with self.db.read_connection() as conn:
            demo_count = conn.execute(text("SELECT COUNT(*) FROM analytics_demo_daily")).scalar_one()
            live_count = conn.execute(text("SELECT COUNT(*) FROM assistance_requests")).scalar_one()
        self.assertGreater(demo_count, 2000)
        self.assertEqual(live_count, 0, "Synthetic rows must never enter the live dispatch queue.")
        customer = self._client_for_role("customer")
        self.assertEqual(customer.get("/api/v1/analytics/demo").status_code, 403)

    def test_production_hides_and_disables_synthetic_analytics(self) -> None:
        production_settings = replace(self.settings, environment="production", allow_demo_reset=False)
        production_app = create_app(
            settings=production_settings,
            db=self.db,
            redis_runtime=self.redis,
            embedding_provider=self.embedder,
            llm_provider=self.llm,
        )
        token = next(item["token"] for item in self.settings.api_tokens if item["role"] == "admin")
        production_client = Client(production_app)
        headers = {"Authorization": f"Bearer {token}"}
        session = production_client.get("/api/v1/session", headers=headers)
        self.assertEqual(session.status_code, 200)
        self.assertFalse(session.get_json()["demo_tools_enabled"])
        self.assertFalse(session.get_json()["demo_reset_enabled"])
        self.assertEqual(production_client.get("/api/v1/analytics/demo", headers=headers).status_code, 404)

    def test_analytics_cache_hits_and_invalidates_after_request_creation(self) -> None:
        first = self.client.get("/api/v1/analytics/overview")
        second = self.client.get("/api/v1/analytics/overview")
        self.assertEqual(first.headers["X-Analytics-Cache"], "MISS")
        self.assertEqual(second.headers["X-Analytics-Cache"], "HIT")
        self.assertEqual(self._create_sample().status_code, 201)
        refreshed = self.client.get("/api/v1/analytics/overview")
        self.assertEqual(refreshed.headers["X-Analytics-Cache"], "MISS")
        self.assertEqual(refreshed.get_json()["open_requests"], 1)

    def test_public_health_minimizes_disclosure_and_readiness_is_admin_only(self) -> None:
        anonymous = Client(self.app)
        live = anonymous.get("/api/v1/health")
        self.assertEqual(live.status_code, 200)
        self.assertEqual(live.get_json()["status"], "alive")
        self.assertNotIn("dependencies", live.get_json())
        self.assertNotIn("postgres", live.get_json())
        self.assertEqual(anonymous.get("/api/v1/health/ready").status_code, 401)
        self.assertEqual(self._client_for_role("customer").get("/api/v1/health/ready").status_code, 403)
        self.assertEqual(self.client.get("/api/v1/health/ready").status_code, 200)
        self.assertEqual(live.headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(live.headers["X-Frame-Options"], "DENY")
        self.assertEqual(live.headers["Cross-Origin-Opener-Policy"], "same-origin")
        self.assertIn("base-uri 'none'", live.headers["Content-Security-Policy"])
        self.assertIn("frame-ancestors 'none'", live.headers["Content-Security-Policy"])

    def test_session_capabilities_are_role_scoped(self) -> None:
        admin = self.client.get("/api/v1/session")
        dispatcher = self._client_for_role("dispatcher").get("/api/v1/session")
        customer = self._client_for_role("customer").get("/api/v1/session")
        self.assertEqual(admin.status_code, 200)
        self.assertEqual(set(admin.get_json()["workspaces"]), {"customer", "dispatcher", "intelligence", "analytics"})
        self.assertEqual(dispatcher.status_code, 200)
        self.assertEqual(set(dispatcher.get_json()["workspaces"]), {"dispatcher", "intelligence", "analytics"})
        self.assertEqual(customer.status_code, 200)
        self.assertEqual(customer.get_json()["workspaces"], ["customer"])
        self.assertEqual(customer.get_json()["policy_id"], "RSA-101")
        self.assertFalse(customer.get_json()["demo_reset_enabled"])
        self.assertFalse(customer.get_json()["demo_tools_enabled"])

    def test_customer_object_level_authorization_blocks_foreign_policy_request_ids(self) -> None:
        own = self._create_sample()
        self.assertEqual(own.status_code, 201)
        foreign_id = "REQ-FOREIGN-POLICY-01"
        now = datetime.now(timezone.utc)
        with self.db.write_transaction() as conn:
            conn.execute(text("""
                INSERT INTO assistance_requests (
                    request_id,policy_id,vehicle_registration,contact_name,contact_phone,
                    issue_type,pincode,location_note,status,assigned_partner_id,version,created_at,updated_at
                ) VALUES (
                    :request_id,'BASIC-202','KA-01-AB-9999','Foreign Customer','+919999999999',
                    'Battery','560102','private test record','OPEN',NULL,1,:created_at,:updated_at
                )
            """), {"request_id": foreign_id, "created_at": now, "updated_at": now})
        customer = self._client_for_role("customer")
        own_id = own.get_json()["request"]["request_id"]
        self.assertEqual(customer.get(f"/api/v1/requests/{own_id}").status_code, 200)
        self.assertEqual(customer.get(f"/api/v1/requests/{foreign_id}").status_code, 403)
        self.assertEqual(customer.get(f"/api/v1/requests/{foreign_id}/history").status_code, 403)
        self.assertEqual(customer.post(f"/api/v1/requests/{foreign_id}/cancel", json={}).status_code, 403)
        self.assertEqual(customer.get("/api/v1/requests?policy_id=BASIC-202").status_code, 403)

    def test_json_mutations_reject_non_json_content_type(self) -> None:
        response = self.client.post(
            "/api/v1/intelligence/compare",
            data='{"incident_ids":[]}',
            content_type="text/plain",
        )
        self.assertEqual(response.status_code, 415)
        self.assertEqual(response.get_json()["error"]["code"], "UNSUPPORTED_MEDIA_TYPE")

    def test_production_api_fails_closed_when_redis_rate_limiter_is_down(self) -> None:
        production_settings = replace(self.settings, environment="production")
        production_app = create_app(
            settings=production_settings,
            db=self.db,
            redis_runtime=self.redis,
            embedding_provider=self.embedder,
            llm_provider=self.llm,
        )
        with patch.object(self.redis, "check_rate_limit", side_effect=__import__("redis").exceptions.ConnectionError("redis down")):
            response = Client(production_app).get(
                "/api/v1/partners",
                headers={"Authorization": "Bearer " + next(item["token"] for item in self.settings.api_tokens if item["role"] == "admin")},
            )
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.get_json()["error"]["code"], "RATE_LIMITER_UNAVAILABLE")

    def test_invalid_bearer_attempts_are_rate_limited_separately(self) -> None:
        anonymous = Client(self.app)
        source_ip = "198.51.100.44"
        for _ in range(self.settings.auth_failure_rate_limit_per_minute):
            response = anonymous.get(
                "/api/v1/session",
                environ_overrides={"REMOTE_ADDR": source_ip},
            )
            self.assertEqual(response.status_code, 401)
        limited = anonymous.get(
            "/api/v1/session",
            environ_overrides={"REMOTE_ADDR": source_ip},
        )
        self.assertEqual(limited.status_code, 429)
        with self.db.read_connection() as conn:
            self.assertEqual(conn.execute(text("SELECT COUNT(*) FROM assistance_requests")).scalar_one(), 0)

    def test_production_disables_synthetic_analytics_endpoint(self) -> None:
        production_settings = replace(
            self.settings,
            environment="production",
            allow_demo_reset=False,
            enable_hsts=True,
        )
        production_app = create_app(
            settings=production_settings,
            db=self.db,
            redis_runtime=self.redis,
            embedding_provider=self.embedder,
            llm_provider=self.llm,
        )
        token = self.settings.api_tokens[0]["token"]
        client = AuthenticatedClient(production_app, token)
        response = client.get("/api/v1/analytics/demo")
        self.assertEqual(response.status_code, 404)
        self.assertIn("Cache-Control", response.headers)
        self.assertIn("frame-src 'none'", response.headers["Content-Security-Policy"])
        self.assertIn("worker-src 'none'", response.headers["Content-Security-Policy"])

    def test_authentication_policy_scope_security_headers_and_legacy_history(self) -> None:
        anonymous = Client(self.app)
        public_health = anonymous.get("/api/v1/health")
        self.assertEqual(public_health.status_code, 200)
        self.assertEqual(public_health.get_json()["request_id"], public_health.headers["X-Request-ID"])
        self.assertNotIn("dependencies", public_health.get_json())
        self.assertNotIn("demo_reset_enabled", public_health.get_json())

        denied = anonymous.get("/api/v1/requests")
        self.assertEqual(denied.status_code, 401)
        self.assertEqual(denied.get_json()["error"]["code"], "UNAUTHENTICATED")
        self.assertEqual(denied.headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(denied.headers["X-Frame-Options"], "DENY")
        self.assertIn("Bearer", denied.headers["WWW-Authenticate"])

        created_response = self._create_sample()
        req = created_response.get_json()["request"]
        self.assertEqual(created_response.get_json()["request_id"], created_response.headers["X-Request-ID"])
        customer = self._client_for_role("customer")
        history = customer.get(f"/api/v1/requests/{req['request_id']}/history")
        self.assertEqual(history.status_code, 200)
        self.assertEqual(history.get_json()["count"], 1)
        self.assertEqual(history.get_json()["assistance_request_id"], req["request_id"])
        self.assertEqual(history.get_json()["request_id"], history.headers["X-Request-ID"])

        customer_payload = {
            "policy_id": "RSA-101",
            "vehicle_registration": "KA-01-AB-1234",
            "contact_name": "Aarav Sharma",
            "contact_phone": "+91-9876543210",
            "issue_type": "Battery",
            "pincode": "560102",
        }
        customer_created = customer.post("/api/v1/requests", json=customer_payload)
        self.assertEqual(customer_created.status_code, 201)
        customer_request_id = customer_created.get_json()["request"]["request_id"]
        customer_history = customer.get(f"/api/v1/requests/{customer_request_id}/history").get_json()["history"]
        customer_subject = next(item["subject"] for item in self.settings.api_tokens if item["role"] == "customer")
        self.assertEqual(customer_history[0]["changed_by"], f"customer:{customer_subject}")

        wrong_policy = customer.get("/api/v1/requests?policy_id=BASIC-202")
        self.assertEqual(wrong_policy.status_code, 403)
        customer_list = customer.get("/api/v1/requests")
        self.assertEqual(customer_list.status_code, 200)
        self.assertEqual(customer_list.get_json()["request_id"], customer_list.headers["X-Request-ID"])
        wrong_create = customer.post(
            "/api/v1/requests",
            json={
                "policy_id": "BASIC-202",
                "vehicle_registration": "KA-01-AB-1234",
                "contact_name": "Aarav Sharma",
                "contact_phone": "+91-9876543210",
                "issue_type": "Battery",
                "pincode": "560102",
            },
        )
        self.assertEqual(wrong_create.status_code, 403)
        self.assertEqual(customer.get("/api/v1/partners").status_code, 403)
        self.assertEqual(customer.post(
            f"/api/v1/requests/{req['request_id']}/assign",
            json={"partner_id": "P-01"},
        ).status_code, 403)

        # The old route accepted POST as well as PATCH for status updates.
        self.assertEqual(
            self.client.post(f"/api/v1/requests/{req['request_id']}/assign", json={"partner_id": "P-01"}).status_code,
            200,
        )
        moved = self.client.post(
            f"/api/v1/requests/{req['request_id']}/status",
            json={"status": "EN_ROUTE"},
        )
        self.assertEqual(moved.status_code, 200)
        history_after_transition = self.client.get(f"/api/v1/requests/{req['request_id']}/history").get_json()["history"]
        admin_subject = next(item["subject"] for item in self.settings.api_tokens if item["role"] == "admin")
        self.assertEqual(history_after_transition[-1]["changed_by"], f"admin:{admin_subject}")
        old_history_contract = self.client.get(f"/api/v1/requests/{req['request_id']}/history")
        self.assertEqual(old_history_contract.status_code, 200)
        self.assertEqual(old_history_contract.get_json()["history"][-1]["new_status"], "EN_ROUTE")

    def test_idempotency_contract_conflict_validation_and_non_poisoning(self) -> None:
        rejected = self._create_sample(policy_id="BASIC-202", idem_key="reusable-after-rejection")
        self.assertEqual(rejected.status_code, 422)
        accepted = self._create_sample(idem_key="reusable-after-rejection")
        self.assertEqual(accepted.status_code, 201)
        equivalent = self.client.post(
            "/api/v1/requests",
            headers={"Idempotency-Key": "reusable-after-rejection"},
            json={
                "policy_id": " rsa-101 ",
                "vehicle_registration": "ka 01 mj 4821",
                "contact_name": "Aarav Sharma",
                "contact_phone": "+91-9876543210",
                "issue_type": "battery",
                "pincode": "560102",
                "location_note": "HSR basement dead battery",
            },
        )
        self.assertEqual(equivalent.status_code, 200)
        replay = self._create_sample(idem_key="reusable-after-rejection")
        self.assertEqual(replay.status_code, 200)

        conflict = self._create_sample(
            issue_type="Tyre",
            idem_key="reusable-after-rejection",
        )
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(conflict.get_json()["error"]["code"], "IDEMPOTENCY_CONFLICT")

        payload = {
            "policy_id": "RSA-101",
            "vehicle_registration": "KA-01-AB-1234",
            "contact_phone": "+91-9876543210",
            "issue_type": "Battery",
            "pincode": "560102",
        }
        empty_key = self.client.post(
            "/api/v1/requests",
            headers={"Idempotency-Key": "   "},
            json=payload,
        )
        self.assertEqual(empty_key.status_code, 400)
        long_key = self.client.post(
            "/api/v1/requests",
            headers={"Idempotency-Key": "x" * 129},
            json=payload,
        )
        self.assertEqual(long_key.status_code, 400)

    def test_concurrent_duplicate_idempotent_submissions_create_one_request(self) -> None:
        from threading import Barrier

        barrier = Barrier(6)
        payload = {
            "policy_id": "RSA-101",
            "vehicle_registration": "KA-01-AB-1234",
            "contact_name": "Aarav Sharma",
            "contact_phone": "+91-9876543210",
            "issue_type": "Battery",
            "pincode": "560102",
            "location_note": "Same request retried concurrently",
        }

        def submit() -> tuple[int, str]:
            client = self._client_for_role("admin")
            barrier.wait()
            response = client.post(
                "/api/v1/requests",
                headers={"Idempotency-Key": "concurrent-identical-key"},
                json=payload,
            )
            data = response.get_json() or {}
            return response.status_code, data.get("request", {}).get("request_id", "")

        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(lambda _: submit(), range(6)))
        self.assertEqual([status for status, _ in results].count(201), 1)
        self.assertEqual([status for status, _ in results].count(200), 5)
        self.assertEqual(len({request_id for _, request_id in results}), 1)

    def test_capacity_two_and_same_request_double_assignment_races(self) -> None:
        from threading import Barrier

        requests = [
            self._create_sample(pincode="560034", issue_type="Battery", idem_key=f"p2-cap-{i}").get_json()["request"]
            for i in range(10)
        ]
        barrier = Barrier(10)

        def assign_p2(item: dict) -> int:
            client = self._client_for_role("admin")
            barrier.wait()
            return client.post(
                f"/api/v1/requests/{item['request_id']}/assign",
                json={"partner_id": "P-02"},
            ).status_code

        with ThreadPoolExecutor(max_workers=10) as pool:
            statuses = list(pool.map(assign_p2, requests))
        self.assertEqual(statuses.count(200), 2)
        self.assertEqual(statuses.count(409), 8)
        partner_p2 = {
            item["partner_id"]: item
            for item in self.client.get("/api/v1/partners").get_json()["partners"]
        }["P-02"]
        self.assertEqual(partner_p2["active_assignments"], 2)
        self.assertEqual(partner_p2["available_capacity"], 0)

        req = self._create_sample(issue_type="Towing", pincode="560102").get_json()["request"]
        barrier = Barrier(2)

        def assign_same_request(partner_id: str) -> int:
            client = self._client_for_role("admin")
            barrier.wait()
            return client.post(
                f"/api/v1/requests/{req['request_id']}/assign",
                json={"partner_id": partner_id},
            ).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            double_assign = list(pool.map(assign_same_request, ["P-01", "P-03"]))
        self.assertEqual(double_assign.count(200), 1)
        self.assertEqual(double_assign.count(409), 1)
        partner_rows = {
            item["partner_id"]: item
            for item in self.client.get("/api/v1/partners").get_json()["partners"]
        }
        self.assertEqual(
            partner_rows["P-01"]["active_assignments"] + partner_rows["P-03"]["active_assignments"],
            1,
        )

    def test_concurrent_assign_and_cancel_keeps_capacity_consistent(self) -> None:
        from threading import Barrier

        req = self._create_sample().get_json()["request"]
        barrier = Barrier(2)

        def assign() -> int:
            client = self._client_for_role("admin")
            barrier.wait()
            return client.post(
                f"/api/v1/requests/{req['request_id']}/assign",
                json={"partner_id": "P-01"},
            ).status_code

        def cancel() -> int:
            client = self._client_for_role("admin")
            barrier.wait()
            return client.post(
                f"/api/v1/requests/{req['request_id']}/cancel",
                json={"actor": "customer:race", "reason": "Concurrent cancellation"},
            ).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            assign_status = pool.submit(assign)
            cancel_status = pool.submit(cancel)
            codes = (assign_status.result(), cancel_status.result())
        self.assertIn(codes, {(409, 200), (200, 200)})
        final_request = self.client.get(f"/api/v1/requests/{req['request_id']}").get_json()["request"]
        self.assertEqual(final_request["status"], "CANCELLED")
        partner = {
            p["partner_id"]: p
            for p in self.client.get("/api/v1/partners").get_json()["partners"]
        }["P-01"]
        self.assertEqual(partner["active_assignments"], 0)
        self.assertEqual(partner["available_capacity"], partner["capacity"])

    def test_outbox_failure_rolls_back_request_and_audit_atomically(self) -> None:
        with self.db.read_connection() as conn:
            before_requests = int(conn.execute(text("SELECT COUNT(*) FROM assistance_requests")).scalar() or 0)
            before_history = int(conn.execute(text("SELECT COUNT(*) FROM request_status_history")).scalar() or 0)

        original_insert = self.app.service.outbox_repo.insert_event

        def fail_outbox(*args, **kwargs):
            raise RuntimeError("Injected outbox failure for rollback test")

        self.app.service.outbox_repo.insert_event = fail_outbox
        try:
            response = self._create_sample()
        finally:
            self.app.service.outbox_repo.insert_event = original_insert

        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.get_json()["error"]["code"], "INTERNAL_SERVER_ERROR")
        with self.db.read_connection() as conn:
            after_requests = int(conn.execute(text("SELECT COUNT(*) FROM assistance_requests")).scalar() or 0)
            after_history = int(conn.execute(text("SELECT COUNT(*) FROM request_status_history")).scalar() or 0)
        self.assertEqual(after_requests, before_requests)
        self.assertEqual(after_history, before_history)

    def test_payload_size_limit_and_demo_reset_disabled_guard(self) -> None:
        too_large = self.client.post(
            "/api/v1/requests",
            data=b"{" + b"x" * (64 * 1024) + b"}",
            content_type="application/json",
        )
        self.assertEqual(too_large.status_code, 413)

        denied_settings = Settings.from_env(
            database_url_override=self.db_url,
            redis_url_override=self.redis_url,
            allow_demo_reset_override=False,
            embedding_provider_override="hash",
            llm_provider_override="none",
        )
        app_with_reset_disabled = create_app(
            settings=denied_settings,
            db=self.db,
            redis_runtime=self.redis,
            embedding_provider=self.embedder,
            llm_provider=self.llm,
        )
        admin_entry = next(item for item in self.settings.api_tokens if item["role"] == "admin")
        denied_admin = AuthenticatedClient(app_with_reset_disabled, admin_entry["token"])
        reset_response = denied_admin.post("/api/v1/admin/reset", json={})
        self.assertEqual(reset_response.status_code, 403)



    def test_original_health_seed_and_policy_response_contract(self) -> None:
        health = self.client.get("/api/v1/health")
        self.assertEqual(health.status_code, 200)
        self.assertEqual(health.get_json()["status"], "alive")

        policies = {
            item["policy_id"]: item
            for item in self.client.get("/api/v1/policies").get_json()["policies"]
        }
        self.assertEqual(set(policies), {"RSA-101", "BASIC-202", "EXPIRED-303"})
        self.assertTrue(policies["RSA-101"]["eligible_for_rsa"])
        self.assertFalse(policies["BASIC-202"]["eligible_for_rsa"])
        self.assertFalse(policies["EXPIRED-303"]["eligible_for_rsa"])

        partners = {
            item["partner_id"]: item
            for item in self.client.get("/api/v1/partners").get_json()["partners"]
        }
        self.assertEqual(set(partners), {"P-01", "P-02", "P-03"})
        self.assertEqual(partners["P-01"]["capacity"], 1)
        self.assertEqual(partners["P-02"]["capacity"], 2)
        self.assertEqual(partners["P-03"]["capacity"], 1)

        created = self._create_sample()
        self.assertEqual(created.status_code, 201)
        self.assertTrue(created.get_json()["accepted"])
        self.assertEqual(created.get_json()["request"]["status"], "OPEN")
        self.assertEqual(self._create_sample(policy_id="BASIC-202").get_json()["error"]["code"], "POLICY_NO_RSA_COVERAGE")
        self.assertEqual(self._create_sample(policy_id="EXPIRED-303").get_json()["error"]["code"], "POLICY_INACTIVE")
        self.assertEqual(self._create_sample(policy_id="UNKNOWN-999").get_json()["error"]["code"], "POLICY_NOT_FOUND")
        self.assertEqual(len(self.client.get("/api/v1/requests").get_json()["requests"]), 1)

    def test_original_full_lifecycle_audit_history_and_capacity_release(self) -> None:
        first = self._create_sample(issue_type="Battery", pincode="560102").get_json()["request"]
        second = self._create_sample(issue_type="Tyre", pincode="560103").get_json()["request"]

        assigned = self.client.post(
            f"/api/v1/requests/{first['request_id']}/assign",
            json={"partner_id": "P-01", "actor": "dispatcher:forged"},
        )
        self.assertEqual(assigned.status_code, 200)
        full = self.client.post(
            f"/api/v1/requests/{second['request_id']}/assign",
            json={"partner_id": "P-01"},
        )
        self.assertEqual(full.status_code, 409)
        self.assertEqual(full.get_json()["error"]["code"], "PARTNER_CAPACITY_EXCEEDED")

        skip = self.client.patch(
            f"/api/v1/requests/{first['request_id']}/status",
            json={"status": "ARRIVED"},
        )
        self.assertEqual(skip.status_code, 409)

        for status in ("EN_ROUTE", "ARRIVED", "COMPLETED"):
            changed = self.client.patch(
                f"/api/v1/requests/{first['request_id']}/status",
                json={"status": status, "actor": "dispatcher:forged", "note": f"Moved to {status}"},
            )
            self.assertEqual(changed.status_code, 200)
            self.assertEqual(changed.get_json()["request"]["status"], status)
            self.assertEqual(
                self.client.post(f"/api/v1/requests/{first['request_id']}/cancel", json={}).status_code,
                409,
            )

        reopen = self.client.patch(
            f"/api/v1/requests/{first['request_id']}/status",
            json={"status": "OPEN"},
        )
        self.assertEqual(reopen.status_code, 409)
        self.assertEqual(reopen.get_json()["error"]["code"], "TERMINAL_STATE_IMMUTABLE")

        history = self.client.get(f"/api/v1/requests/{first['request_id']}/history").get_json()["history"]
        self.assertEqual(
            [(item["previous_status"], item["new_status"]) for item in history],
            [
                (None, "OPEN"),
                ("OPEN", "ASSIGNED"),
                ("ASSIGNED", "EN_ROUTE"),
                ("EN_ROUTE", "ARRIVED"),
                ("ARRIVED", "COMPLETED"),
            ],
        )
        admin_subject = next(item["subject"] for item in self.settings.api_tokens if item["role"] == "admin")
        self.assertTrue(all(item["changed_at"].endswith("Z") for item in history))
        self.assertTrue(all(item["changed_by"] == f"admin:{admin_subject}" for item in history))

        self.assertEqual(
            self.client.post(f"/api/v1/requests/{second['request_id']}/assign", json={"partner_id": "P-01"}).status_code,
            200,
        )
        cancelled = self.client.post(
            f"/api/v1/requests/{second['request_id']}/cancel",
            json={"actor": "dispatcher:spoof", "reason": "No longer needed"},
        )
        self.assertEqual(cancelled.status_code, 200)
        self.assertEqual(cancelled.get_json()["request"]["status"], "CANCELLED")
        reopened = self.client.patch(
            f"/api/v1/requests/{second['request_id']}/status",
            json={"status": "OPEN"},
        )
        self.assertEqual(reopened.status_code, 409)
        self.assertEqual(reopened.get_json()["error"]["code"], "TERMINAL_STATE_IMMUTABLE")

        partner = {
            item["partner_id"]: item
            for item in self.client.get("/api/v1/partners").get_json()["partners"]
        }["P-01"]
        self.assertEqual(partner["available_capacity"], 1)
        self.assertEqual(partner["active_assignments"], 0)

    def test_original_http_errors_static_assets_and_reset_guard(self) -> None:
        bad_json = self.client.post(
            "/api/v1/requests",
            data="{not-json",
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(bad_json.status_code, 400)
        self.assertEqual(bad_json.get_json()["error"]["code"], "VALIDATION_ERROR")
        oversized = self.client.post(
            "/api/v1/requests",
            data="x" * (65 * 1024),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(oversized.status_code, 413)
        self.assertEqual(self.client.delete("/api/v1/requests").status_code, 405)

        index = self.client.get("/")
        self.assertEqual(index.status_code, 200)
        self.assertIn(b"ACKO Roadside Assistance", index.data)
        self.assertEqual(self.client.get("/static/styles.css").status_code, 200)
        self.assertEqual(self.client.get("/static/app.js").status_code, 200)
        self.assertEqual(self.client.get("/static/..%2Fconfig.py").status_code, 404)

        denied_settings = Settings.from_env(
            database_url_override=self.db_url,
            redis_url_override=self.redis_url,
            allow_demo_reset_override=False,
            embedding_provider_override="hash",
            llm_provider_override="none",
        )
        denied_app = create_app(
            settings=denied_settings,
            db=self.db,
            redis_runtime=self.redis,
            embedding_provider=self.embedder,
            llm_provider=self.llm,
        )
        admin_entry = next(item for item in self.settings.api_tokens if item["role"] == "admin")
        denied_client = AuthenticatedClient(denied_app, admin_entry["token"])
        response = denied_client.post("/api/v1/admin/reset", json={})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.get_json()["error"]["code"], "DEMO_RESET_DISABLED")

    def test_original_partner_errors_filters_and_state_machine_api_contract(self) -> None:
        tow = self._create_sample(issue_type="Towing", pincode="560102").get_json()["request"]
        wrong_pin = self.client.post(
            f"/api/v1/requests/{tow['request_id']}/assign",
            json={"partner_id": "P-02"},
        )
        self.assertEqual(wrong_pin.status_code, 422)
        self.assertEqual(wrong_pin.get_json()["error"]["code"], "PARTNER_PINCODE_MISMATCH")

        battery = self._create_sample(issue_type="Battery", pincode="560102").get_json()["request"]
        wrong_service = self.client.post(
            f"/api/v1/requests/{battery['request_id']}/assign",
            json={"partner_id": "P-03"},
        )
        self.assertEqual(wrong_service.status_code, 422)
        self.assertEqual(wrong_service.get_json()["error"]["code"], "PARTNER_SERVICE_UNSUPPORTED")

        missing_partner = self.client.post(
            f"/api/v1/requests/{battery['request_id']}/assign",
            json={"partner_id": "P-99"},
        )
        self.assertEqual(missing_partner.status_code, 404)
        self.assertEqual(missing_partner.get_json()["error"]["code"], "PARTNER_NOT_FOUND")

        direct_assigned = self.client.patch(
            f"/api/v1/requests/{battery['request_id']}/status",
            json={"status": "ASSIGNED"},
        )
        self.assertEqual(direct_assigned.status_code, 409)
        self.assertEqual(direct_assigned.get_json()["error"]["code"], "ASSIGNMENT_REQUIRED")
        direct_en_route = self.client.patch(
            f"/api/v1/requests/{battery['request_id']}/status",
            json={"status": "EN_ROUTE"},
        )
        self.assertEqual(direct_en_route.status_code, 409)

        for query in (
            "/api/v1/requests?status=BOGUS",
            "/api/v1/requests?pincode=123",
            "/api/v1/requests?issue_type=CarWash",
        ):
            self.assertEqual(self.client.get(query).status_code, 400)

    def test_cancel_open_request_filters_and_persistence_after_new_database_instance(self) -> None:
        first = self._create_sample(issue_type="Battery", pincode="560102").get_json()["request"]
        second = self._create_sample(issue_type="Lockout", pincode="560034").get_json()["request"]
        cancelled = self.client.post(
            f"/api/v1/requests/{first['request_id']}/cancel",
            json={"reason": "Resolved before dispatch"},
        )
        self.assertEqual(cancelled.status_code, 200)
        self.assertEqual(cancelled.get_json()["request"]["status"], "CANCELLED")

        open_items = self.client.get("/api/v1/requests?status=OPEN").get_json()["requests"]
        self.assertEqual([item["request_id"] for item in open_items], [second["request_id"]])
        filtered = self.client.get("/api/v1/requests?pincode=560034&issue_type=Lockout")
        self.assertEqual([item["request_id"] for item in filtered.get_json()["requests"]], [second["request_id"]])

        reopened_connection = Database(self.db_url)
        try:
            restarted_app = create_app(
                settings=self.settings,
                db=reopened_connection,
                redis_runtime=self.redis,
                embedding_provider=self.embedder,
                llm_provider=self.llm,
            )
            admin_entry = next(item for item in self.settings.api_tokens if item["role"] == "admin")
            restarted_client = AuthenticatedClient(restarted_app, admin_entry["token"])
            persisted = restarted_client.get(f"/api/v1/requests/{second['request_id']}")
            self.assertEqual(persisted.status_code, 200)
            self.assertEqual(persisted.get_json()["request"]["request_id"], second["request_id"])
        finally:
            reopened_connection.close()

    def test_outbox_consumer_duplicate_delivery_and_malformed_message_dlq(self) -> None:
        import uuid
        from app.database import utc_now_iso

        worker = EventConsumerWorker(
            self.db,
            self.redis,
            self.app.intelligence,
            consumer_name="test-dedup-consumer",
        )
        self.redis.ensure_consumer_group()
        event_id = str(uuid.uuid4())
        payload = {
            "event_type": "NOOP_TEST_EVENT",
            "request_id": "",
        }
        self.redis.publish_stream_event(
            event_id=event_id,
            aggregate_type="TEST",
            aggregate_id="",
            event_type="NOOP_TEST_EVENT",
            payload=payload,
            created_at=utc_now_iso(),
        )
        first = worker.run_once(block_ms=100, count=10)
        self.assertGreaterEqual(first["processed"], 1)

        self.redis.publish_stream_event(
            event_id=event_id,
            aggregate_type="TEST",
            aggregate_id="",
            event_type="NOOP_TEST_EVENT",
            payload=payload,
            created_at=utc_now_iso(),
        )
        duplicate = worker.run_once(block_ms=100, count=10)
        self.assertGreaterEqual(duplicate["duplicate_skipped"], 1)

        self.redis.client.xadd(self.redis.event_stream, {"event_type": "MALFORMED", "payload": "{}"})
        malformed = worker.run_once(block_ms=100, count=10)
        self.assertGreaterEqual(malformed["dlq"], 1)
        self.assertGreater(self.redis.client.xlen(self.redis.dlq_stream), 0)

    def test_eligible_partner_discovery_reports_rejection_reasons(self) -> None:
        created = self._create_sample()
        self.assertEqual(created.status_code, 201)
        request_id = created.get_json()["request"]["request_id"]

        response = self.client.get(
            f"/api/v1/requests/{request_id}/eligible-partners?include_ineligible=true"
        )
        self.assertEqual(response.status_code, 200)
        result = response.get_json()
        self.assertEqual(result["assistance_request_id"], request_id)
        self.assertEqual(result["request_id"], response.headers["X-Request-ID"])
        self.assertEqual(result["request_status"], "OPEN")
        self.assertTrue(result["can_assign"])
        self.assertEqual(
            [partner["partner_id"] for partner in result["eligible_partners"]],
            ["P-01"],
        )
        ineligible = {partner["partner_id"]: partner for partner in result["ineligible_partners"]}
        self.assertIn("Does not serve pincode 560102", ineligible["P-02"]["ineligibility_reasons"])
        self.assertTrue(ineligible["P-03"]["ineligibility_reasons"])

        filtered = self.client.get(f"/api/v1/requests/{request_id}/eligible-partners")
        self.assertEqual(filtered.status_code, 200)
        self.assertNotIn("ineligible_partners", filtered.get_json())

    def test_end_to_end_lifecycle_outbox_stream_pgvector_and_rag(self) -> None:
        # 1. Policy eligibility rejections
        no_coverage = self._create_sample(policy_id="BASIC-202")
        self.assertEqual(no_coverage.status_code, 422)
        self.assertEqual(no_coverage.get_json()["error"]["code"], "POLICY_NO_RSA_COVERAGE")
        inactive = self._create_sample(policy_id="EXPIRED-303")
        self.assertEqual(inactive.status_code, 422)
        self.assertEqual(inactive.get_json()["error"]["code"], "POLICY_INACTIVE")

        # 2. Idempotent create
        r1 = self._create_sample(idem_key="idem-e2e-1")
        self.assertEqual(r1.status_code, 201)
        req_id = r1.get_json()["request"]["request_id"]

        r1_replay = self._create_sample(idem_key="idem-e2e-1")
        self.assertEqual(r1_replay.status_code, 200)
        self.assertTrue(r1_replay.get_json()["idempotent_replay"])
        self.assertEqual(r1_replay.get_json()["request"]["request_id"], req_id)

        # 3. Assign P-01, progress through full lifecycle
        self.assertEqual(
            self.client.post(f"/api/v1/requests/{req_id}/assign", json={"partner_id": "P-01"}).status_code,
            200,
        )
        self.assertEqual(
            self.client.patch(f"/api/v1/requests/{req_id}/status", json={"status": "EN_ROUTE"}).status_code,
            200,
        )
        # Cancellation blocked once EN_ROUTE
        self.assertEqual(
            self.client.post(f"/api/v1/requests/{req_id}/cancel", json={}).status_code,
            409,
        )
        self.assertEqual(
            self.client.patch(f"/api/v1/requests/{req_id}/status", json={"status": "ARRIVED"}).status_code,
            200,
        )
        self.assertEqual(
            self.client.patch(
                f"/api/v1/requests/{req_id}/status",
                json={
                    "status": "COMPLETED",
                    "note": "Portable lithium jump-pack started vehicle in basement; alternator 14.2V for Aarav Sharma +91-9876543210.",
                },
            ).status_code,
            200,
        )

        # 4. Run OutboxPublisherWorker -> Redis Streams -> EventConsumerWorker
        publisher = OutboxPublisherWorker(self.db, self.redis)
        original_publish = self.redis.publish_stream_event
        committed_claims: list[str] = []

        def assert_claim_committed(**event):
            # A second connection must see the lease before the Redis network call.
            # If the publisher holds its claim transaction open during xadd, this
            # read sees the previous committed row state and the assertion fails.
            with self.db.read_connection() as conn:
                lease = conn.execute(
                    text(
                        """
                        SELECT lease_owner, lease_expires_at, published_at
                        FROM event_outbox
                        WHERE event_id = :event_id
                        """
                    ),
                    {"event_id": event["event_id"]},
                ).mappings().first()
            self.assertIsNotNone(lease)
            self.assertTrue(str(lease["lease_owner"]).startswith("outbox-"))
            self.assertIsNotNone(lease["lease_expires_at"])
            self.assertIsNone(lease["published_at"])
            committed_claims.append(event["event_id"])
            return original_publish(**event)

        self.redis.publish_stream_event = assert_claim_committed
        try:
            pub_stats = publisher.run_once()
        finally:
            self.redis.publish_stream_event = original_publish

        self.assertGreaterEqual(pub_stats["published"], 5)
        self.assertGreaterEqual(len(committed_claims), 5)
        with self.db.read_connection() as conn:
            self.assertEqual(
                int(
                    conn.execute(
                        text(
                            """
                            SELECT COUNT(*)
                            FROM event_outbox
                            WHERE published_at IS NULL
                               OR lease_owner IS NOT NULL
                               OR lease_expires_at IS NOT NULL
                            """
                        )
                    ).scalar()
                    or 0
                ),
                0,
            )

        consumer = EventConsumerWorker(self.db, self.redis, self.app.intelligence, consumer_name="test-c1")
        cons_stats = consumer.run_once(block_ms=100)
        self.assertGreaterEqual(cons_stats["processed"], 5)

        # 5. Verify completed incident was auto-indexed without PII
        with self.db.read_connection() as conn:
            chunk_row = conn.execute(
                text("SELECT content FROM knowledge_chunks WHERE source_type = 'INCIDENT' AND source_id = :sid"),
                {"sid": req_id},
            ).mappings().first()
        self.assertIsNotNone(chunk_row)
        self.assertNotIn("Aarav Sharma", chunk_row["content"])
        self.assertNotIn("9876543210", chunk_row["content"])
        self.assertIn("14.2V", chunk_row["content"])

        # 6. Ingest SOPs + run hybrid search + grounded RAG
        self.assertEqual(self.client.post("/api/v1/intelligence/ingest").status_code, 200)
        search_res = self.client.post(
            "/api/v1/intelligence/search",
            json={"query": "portable lithium jump-pack basement alternator 14.2V", "filters": {"pincode": "560102"}},
        )
        self.assertEqual(search_res.status_code, 200)
        results = search_res.get_json()["results"]
        self.assertTrue(any(r["source_id"] == req_id for r in results))

        ask_res = self.client.post(
            "/api/v1/intelligence/ask",
            json={"question": "How should we handle a dead battery in low-clearance basement parking?", "request_id": req_id},
        )
        self.assertEqual(ask_res.status_code, 200)
        ask_json = ask_res.get_json()
        self.assertFalse(ask_json["insufficient_evidence"])
        self.assertGreater(len(ask_json["citations"]), 0)

    def test_concurrent_partner_capacity_race_prevented(self) -> None:
        # P-01 has capacity=1 in pincode 560102
        req_ids = []
        for idx in range(10):
            r = self._create_sample(idem_key=f"race-create-{idx}")
            self.assertEqual(r.status_code, 201)
            req_ids.append(r.get_json()["request"]["request_id"])

        from threading import Barrier
        barrier = Barrier(10)

        def try_assign(rid: str) -> int:
            local_client = self._client_for_role("admin")
            barrier.wait()
            resp = local_client.post(f"/api/v1/requests/{rid}/assign", json={"partner_id": "P-01"})
            return resp.status_code

        with ThreadPoolExecutor(max_workers=10) as pool:
            statuses = list(pool.map(try_assign, req_ids))

        self.assertEqual(statuses.count(200), 1)
        self.assertEqual(statuses.count(409), 9)

    def test_redis_down_graceful_degradation_and_outbox_buffering(self) -> None:
        bad_redis = RedisRuntime("redis://127.0.0.1:6399/0")
        degraded_app = create_app(
            settings=self.settings,
            db=self.db,
            redis_runtime=bad_redis,
            embedding_provider=self.embedder,
            llm_provider=self.llm,
        )
        admin_entry = next(item for item in self.settings.api_tokens if item["role"] == "admin")
        degraded_client = AuthenticatedClient(degraded_app, admin_entry["token"])

        health = degraded_client.get("/api/v1/health/ready")
        self.assertEqual(health.status_code, 200)
        self.assertEqual(health.get_json()["status"], "degraded")

        create_resp = degraded_client.post(
            "/api/v1/requests",
            json={
                "policy_id": "RSA-101",
                "vehicle_registration": "KA-01-DE-9001",
                "contact_name": "Aarav Sharma",
                "contact_phone": "+91-9876543210",
                "issue_type": "Battery",
                "pincode": "560102",
            },
        )
        self.assertEqual(create_resp.status_code, 201)
        bad_redis.close()

        # Verify event was buffered in PostgreSQL outbox and can be drained by healthy Redis
        publisher = OutboxPublisherWorker(self.db, self.redis)
        stats = publisher.run_once()
        self.assertGreaterEqual(stats["published"], 1)

    def test_sqlite_to_postgres_migration_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sqlite_path = Path(tmp) / "legacy_rsa.db"
            conn = sqlite3.connect(str(sqlite_path))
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

                INSERT INTO policies VALUES ('RSA-999', 'Legacy Holder', 'ACTIVE', 1, '2026-11-01T10:00:00Z');
                INSERT INTO assistance_requests VALUES (
                    'REQ-LEG001', 'RSA-999', 'KA-05-AA-1234', 'Legacy Holder', '+91-9000011111',
                    'Tyre', '560034', 'Legacy note', 'OPEN', NULL, 1, '2026-11-01T10:01:00Z', '2026-11-01T10:01:00Z'
                );
                INSERT INTO request_status_history VALUES (
                    9001, 'REQ-LEG001', NULL, 'OPEN', 'customer:Legacy', 'Migrated row', '2026-11-01T10:01:00Z'
                );
                """
            )
            conn.commit()
            conn.close()

            r_dry = migrate_sqlite_to_postgres(sqlite_path=sqlite_path, database_url=self.db_url, apply=False)
            self.assertTrue(r_dry.ok)
            r_apply_1 = migrate_sqlite_to_postgres(sqlite_path=sqlite_path, database_url=self.db_url, apply=True)
            self.assertTrue(r_apply_1.ok)
            self.assertEqual(r_apply_1.inserted_counts["assistance_requests"], 1)

            r_apply_2 = migrate_sqlite_to_postgres(sqlite_path=sqlite_path, database_url=self.db_url, apply=True)
            self.assertTrue(r_apply_2.ok)
            self.assertEqual(r_apply_2.inserted_counts["assistance_requests"], 0)
            self.assertEqual(r_apply_2.skipped_duplicates["assistance_requests"], 1)


if __name__ == "__main__":
    unittest.main()
