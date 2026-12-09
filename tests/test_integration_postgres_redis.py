from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from sqlalchemy import text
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
        cls.client = Client(cls.app)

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

    def test_eligible_partner_discovery_reports_rejection_reasons(self) -> None:
        created = self._create_sample()
        self.assertEqual(created.status_code, 201)
        request_id = created.get_json()["request"]["request_id"]

        response = self.client.get(
            f"/api/v1/requests/{request_id}/eligible-partners?include_ineligible=true"
        )
        self.assertEqual(response.status_code, 200)
        result = response.get_json()
        self.assertEqual(result["request_id"], request_id)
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
        self.assertEqual(self._create_sample(policy_id="BASIC-202").status_code, 422)
        self.assertEqual(self._create_sample(policy_id="EXPIRED-303").status_code, 422)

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
        pub_stats = publisher.run_once()
        self.assertGreaterEqual(pub_stats["published"], 5)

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
        for idx in range(5):
            r = self._create_sample(idem_key=f"race-create-{idx}")
            self.assertEqual(r.status_code, 201)
            req_ids.append(r.get_json()["request"]["request_id"])

        def try_assign(rid: str) -> int:
            local_client = Client(self.app)
            resp = local_client.post(f"/api/v1/requests/{rid}/assign", json={"partner_id": "P-01"})
            return resp.status_code

        with ThreadPoolExecutor(max_workers=5) as pool:
            statuses = list(pool.map(try_assign, req_ids))

        self.assertEqual(statuses.count(200), 1)
        self.assertEqual(statuses.count(409), 4)

    def test_redis_down_graceful_degradation_and_outbox_buffering(self) -> None:
        bad_redis = RedisRuntime("redis://127.0.0.1:6399/0")
        degraded_app = create_app(
            settings=self.settings,
            db=self.db,
            redis_runtime=bad_redis,
            embedding_provider=self.embedder,
            llm_provider=self.llm,
        )
        degraded_client = Client(degraded_app)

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
