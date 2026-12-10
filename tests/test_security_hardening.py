from __future__ import annotations

import hashlib
import json
import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch

import redis
from werkzeug.test import EnvironBuilder
from werkzeug.wrappers import Request

from app.config import Settings
from app.domain.errors import AppError
from app.infrastructure.redis.client import RedisRuntime
from app.security.auth import authenticate_request


def production_env(registry: dict) -> dict[str, str]:
    return {
        "APP_ENV": "production",
        "AUTH_ENABLED": "true",
        "ALLOW_DEMO_RESET": "false",
        "ENABLE_HSTS": "true",
        "DATABASE_URL": "postgresql+psycopg://rsa_api:secret@db:5432/rsa_neon",
        "REDIS_URL": "redis://:secret@redis:6379/0",
        "API_TOKENS_JSON": json.dumps(registry),
        "TRUSTED_PROXY_HOPS": "1",
    }


class ProductionConfigurationTests(unittest.TestCase):
    def test_production_rejects_disabled_authentication(self) -> None:
        with patch.dict(os.environ, {"APP_ENV": "production", "AUTH_ENABLED": "false"}, clear=True):
            with self.assertRaisesRegex(ValueError, "cannot be disabled"):
                Settings.from_env()

    def test_production_rejects_plaintext_token_registry(self) -> None:
        registry = {"tokens": [{"token": "a" * 48, "role": "admin", "subject": "admin"}]}
        with patch.dict(os.environ, production_env(registry), clear=True):
            with self.assertRaisesRegex(ValueError, "SHA-256 token_hash"):
                Settings.from_env()

    def test_production_accepts_hash_only_short_lived_registry(self) -> None:
        raw = "rsa_" + "x" * 64
        token_id = "token-admin-01"
        registry = {"tokens": [{
            "token_id": token_id,
            "token_hash": hashlib.sha256(raw.encode()).hexdigest(),
            "role": "admin",
            "subject": "rsa-admin",
            "expires_at": (datetime.now(timezone.utc) + timedelta(days=30)).isoformat(),
        }]}
        with patch.dict(os.environ, production_env(registry), clear=True):
            settings = Settings.from_env()
        self.assertEqual(settings.environment, "production")
        self.assertTrue(settings.enable_hsts)
        self.assertEqual(settings.api_tokens[0]["token"], "")
        self.assertEqual(settings.api_tokens[0]["token_id"], token_id)

    def test_production_rejects_token_registry_with_plaintext_even_if_hash_exists(self) -> None:
        raw = "rsa_" + "v" * 64
        registry = {"tokens": [{
            "token": raw,
            "token_id": "token-admin-03",
            "token_hash": hashlib.sha256(raw.encode()).hexdigest(),
            "role": "admin",
            "subject": "rsa-admin",
            "expires_at": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
        }]}
        with patch.dict(os.environ, production_env(registry), clear=True):
            with self.assertRaisesRegex(ValueError, "omit plaintext token fields"):
                Settings.from_env()

    def test_production_requires_a_trusted_ingress_hop(self) -> None:
        raw = "rsa_" + "w" * 64
        registry = {"tokens": [{
            "token_id": "token-admin-04",
            "token_hash": hashlib.sha256(raw.encode()).hexdigest(),
            "role": "admin",
            "subject": "rsa-admin",
            "expires_at": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
        }]}
        env = production_env(registry)
        env.pop("TRUSTED_PROXY_HOPS")
        with patch.dict(os.environ, env, clear=True):
            with self.assertRaisesRegex(ValueError, "TRUSTED_PROXY_HOPS"):
                Settings.from_env()

    def test_non_api_production_components_do_not_require_api_token_registry(self) -> None:
        raw = "rsa_" + "u" * 64
        registry = {"tokens": [{
            "token_id": "token-admin-05",
            "token_hash": hashlib.sha256(raw.encode()).hexdigest(),
            "role": "admin",
            "subject": "rsa-admin",
            "expires_at": (datetime.now(timezone.utc) + timedelta(days=30)).isoformat(),
        }]}
        for component in ("migrate", "outbox", "event-worker"):
            env = production_env(registry)
            env["APP_COMPONENT"] = component
            env.pop("API_TOKENS_JSON")
            if component == "migrate":
                env.pop("REDIS_URL")
            with self.subTest(component=component), patch.dict(os.environ, env, clear=True):
                settings = Settings.from_env()
            self.assertEqual(settings.component, component)
            self.assertEqual(settings.api_tokens, ())

    def test_production_rejects_unknown_component(self) -> None:
        env = production_env({"tokens": []})
        env["APP_COMPONENT"] = "background-root"
        with patch.dict(os.environ, env, clear=True):
            with self.assertRaisesRegex(ValueError, "APP_COMPONENT"):
                Settings.from_env()

    def test_production_rejects_disabled_auth_failure_limit(self) -> None:
        raw = "rsa_" + "v" * 64
        registry = {"tokens": [{
            "token_id": "token-admin-06",
            "token_hash": hashlib.sha256(raw.encode()).hexdigest(),
            "role": "admin",
            "subject": "rsa-admin",
            "expires_at": (datetime.now(timezone.utc) + timedelta(days=30)).isoformat(),
        }]}
        env = production_env(registry)
        env["AUTH_FAILURE_RATE_LIMIT_PER_MINUTE"] = "0"
        with patch.dict(os.environ, env, clear=True):
            with self.assertRaisesRegex(ValueError, "rate limits must be positive"):
                Settings.from_env()

    def test_production_rejects_expiry_beyond_90_days(self) -> None:
        raw = "rsa_" + "y" * 64
        registry = {"tokens": [{
            "token_id": "token-admin-02",
            "token_hash": hashlib.sha256(raw.encode()).hexdigest(),
            "role": "admin",
            "subject": "rsa-admin",
            "expires_at": (datetime.now(timezone.utc) + timedelta(days=91)).isoformat(),
        }]}
        with patch.dict(os.environ, production_env(registry), clear=True):
            with self.assertRaisesRegex(ValueError, "90 days"):
                Settings.from_env()


class HashedBearerAuthenticationTests(unittest.TestCase):
    def test_sha256_registry_authenticates_without_retaining_plaintext(self) -> None:
        token = "rsa_" + "z" * 64
        entry = {
            "token": "",
            "token_hash": hashlib.sha256(token.encode()).hexdigest(),
            "token_id": "token-dispatcher-1",
            "role": "dispatcher",
            "subject": "dispatch-01",
            "policy_id": "",
            "expires_at": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
        }
        request = Request(EnvironBuilder(headers={"Authorization": f"Bearer {token}"}).get_environ())
        principal = authenticate_request(request, enabled=True, token_registry=[entry])
        self.assertEqual(principal.role, "dispatcher")
        self.assertEqual(principal.token_id, "token-dispatcher-1")

    def test_expired_hashed_token_is_rejected(self) -> None:
        token = "rsa_" + "z" * 64
        entry = {
            "token_hash": hashlib.sha256(token.encode()).hexdigest(),
            "token_id": "token-expired-1",
            "role": "admin",
            "subject": "admin",
            "expires_at": (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(),
        }
        request = Request(EnvironBuilder(headers={"Authorization": f"Bearer {token}"}).get_environ())
        with self.assertRaises(AppError) as ctx:
            authenticate_request(request, enabled=True, token_registry=[entry])
        self.assertEqual(ctx.exception.status_code, 401)

    def test_tokens_with_whitespace_or_excessive_length_are_rejected(self) -> None:
        for token in ("bad token", "x" * 513):
            request = Request(EnvironBuilder(headers={"Authorization": f"Bearer {token}"}).get_environ())
            with self.assertRaises(AppError):
                authenticate_request(request, enabled=True, token_registry=[])


class RedisRateLimitFailureTests(unittest.TestCase):
    def test_rate_limit_fails_closed_when_requested(self) -> None:
        runtime = RedisRuntime("redis://localhost:6379/0")
        runtime.client.pipeline = Mock(side_effect=redis.exceptions.ConnectionError("redis unavailable"))
        try:
            with self.assertRaises(redis.exceptions.RedisError):
                runtime.check_rate_limit(bucket="api", limit=10, fail_closed=True)
        finally:
            runtime.close()

    def test_development_rate_limit_keeps_documented_graceful_degradation(self) -> None:
        runtime = RedisRuntime("redis://localhost:6379/0")
        runtime.client.pipeline = Mock(side_effect=redis.exceptions.ConnectionError("redis unavailable"))
        try:
            allowed, remaining, _ = runtime.check_rate_limit(bucket="api", limit=10, fail_closed=False)
        finally:
            runtime.close()
        self.assertTrue(allowed)
        self.assertEqual(remaining, 10)


if __name__ == "__main__":
    unittest.main()
