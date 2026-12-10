from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass


def _env_value(name: str, default: str = "") -> str:
    """Read a setting directly or from a mounted *_FILE secret."""
    file_path = os.getenv(f"{name}_FILE", "").strip()
    if file_path:
        from pathlib import Path
        try:
            return Path(file_path).read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise ValueError(f"Unable to read secret file configured by {name}_FILE.") from exc
    return os.getenv(name, default)


def _env_bool(name: str, default: bool = False) -> bool:
    raw = _env_value(name, "true" if default else "false").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def normalize_database_url(url: str) -> str:
    """Ensures PostgreSQL URLs use the psycopg 3 SQLAlchemy dialect."""
    cleaned = url.strip()
    if cleaned.startswith("postgres://"):
        return "postgresql+psycopg://" + cleaned[len("postgres://") :]
    if cleaned.startswith("postgresql://") and "+psycopg" not in cleaned:
        return "postgresql+psycopg://" + cleaned[len("postgresql://") :]
    return cleaned


@dataclass(frozen=True)
class Settings:
    host: str
    port: int
    database_url: str
    db_pool_size: int
    db_max_overflow: int
    db_pool_timeout: int
    redis_url: str
    redis_event_stream: str
    redis_dlq_stream: str
    redis_consumer_group: str
    redis_consumer_name: str
    redis_cache_ttl_seconds: int
    rate_limit_requests_per_minute: int
    outbox_poll_interval_seconds: float
    outbox_batch_size: int
    outbox_max_backoff_seconds: int
    worker_max_retries: int
    worker_autoclaim_idle_ms: int
    embedding_provider: str
    embedding_model: str
    embedding_dimensions: int
    embedding_api_key: str
    embedding_api_base_url: str
    llm_provider: str
    llm_model: str
    llm_api_key: str
    llm_api_base_url: str
    llm_timeout_seconds: int
    rag_min_similarity: float
    allow_demo_reset: bool
    auth_enabled: bool
    api_tokens: tuple[dict[str, str], ...]
    embedding_model_revision: str
    log_level: str
    environment: str
    component: str
    enable_hsts: bool
    api_rate_limit_requests_per_minute: int
    trusted_proxy_hops: int
    auth_failure_rate_limit_per_minute: int
    request_creation_rate_limit_per_minute: int
    intelligence_rate_limit_per_minute: int
    knowledge_ingest_rate_limit_per_hour: int

    @classmethod
    def from_env(
        cls,
        *,
        database_url_override: str | None = None,
        redis_url_override: str | None = None,
        allow_demo_reset_override: bool | None = None,
        embedding_provider_override: str | None = None,
        llm_provider_override: str | None = None,
    ) -> "Settings":
        environment = _env_value("APP_ENV", "development").strip().lower()
        if environment not in {"development", "test", "staging", "production"}:
            raise ValueError("APP_ENV must be development, test, staging, or production.")
        component = _env_value("APP_COMPONENT", "api").strip().lower()
        if component not in {"api", "migrate", "outbox", "event-worker"}:
            raise ValueError("APP_COMPONENT must be api, migrate, outbox, or event-worker.")
        raw_db_url = database_url_override or _env_value(
            "DATABASE_URL",
            "postgresql+psycopg://rsa_user:rsa_password@localhost:5432/rsa_neon",
        )
        db_url = normalize_database_url(raw_db_url)
        if not db_url.startswith("postgresql"):
            raise ValueError(
                "DATABASE_URL must point to PostgreSQL (e.g., postgresql+psycopg://...)."
            )

        allow_reset = (
            allow_demo_reset_override
            if allow_demo_reset_override is not None
            else _env_bool("ALLOW_DEMO_RESET", False)
        )
        auth_enabled = _env_bool("AUTH_ENABLED", True)
        if environment == "production" and not auth_enabled:
            raise ValueError("AUTH_ENABLED cannot be disabled when APP_ENV=production.")
        if environment == "production" and allow_reset:
            raise ValueError("ALLOW_DEMO_RESET must be false when APP_ENV=production.")
        trusted_proxy_hops = int(_env_value("TRUSTED_PROXY_HOPS", "0"))
        if not 0 <= trusted_proxy_hops <= 5:
            raise ValueError("TRUSTED_PROXY_HOPS must be between 0 and 5.")
        if environment == "production" and trusted_proxy_hops < 1:
            raise ValueError("Production requires TRUSTED_PROXY_HOPS >= 1 behind a trusted TLS ingress.")
        if environment == "production":
            required_secrets = ["DATABASE_URL"]
            if component in {"api", "outbox", "event-worker"}:
                required_secrets.append("REDIS_URL")
            for secret_name in required_secrets:
                if not os.getenv(secret_name) and not os.getenv(f"{secret_name}_FILE"):
                    raise ValueError(f"{secret_name} or {secret_name}_FILE must be configured in production.")
            if component == "api" and not os.getenv("API_TOKENS_JSON") and not os.getenv("API_TOKENS_JSON_FILE"):
                raise ValueError("API_TOKENS_JSON or API_TOKENS_JSON_FILE must be configured for the production API component.")
        token_payload = _env_value("API_TOKENS_JSON", "").strip()
        try:
            decoded_tokens = json.loads(token_payload) if token_payload else {"tokens": []}
        except json.JSONDecodeError as exc:
            raise ValueError("API_TOKENS_JSON must contain valid JSON.") from exc
        raw_tokens = decoded_tokens.get("tokens", []) if isinstance(decoded_tokens, dict) else None
        if not isinstance(raw_tokens, list):
            raise ValueError("API_TOKENS_JSON must be an object containing a tokens array.")
        if len(raw_tokens) > 100:
            raise ValueError("API_TOKENS_JSON cannot contain more than 100 active token entries.")
        if len(token_payload.encode("utf-8")) > 128 * 1024:
            raise ValueError("API_TOKENS_JSON exceeds the 128 KB configuration limit.")
        from datetime import datetime, timezone, timedelta
        api_tokens: list[dict[str, str]] = []
        seen_tokens: set[str] = set()
        seen_token_ids: set[str] = set()
        for item in raw_tokens:
            if not isinstance(item, dict):
                raise ValueError("Each API token entry must be a JSON object.")
            token = str(item.get("token", ""))
            token_hash = str(item.get("token_hash", "")).lower()
            role = str(item.get("role", "")).lower()
            subject = str(item.get("subject", "")).strip()
            policy_id = str(item.get("policy_id", "")).strip().upper()
            token_id = str(item.get("token_id", "")).strip()
            expires_at = str(item.get("expires_at", "")).strip()
            if role not in {"admin", "dispatcher", "customer"} or not subject:
                raise ValueError("API token entries require a valid role and subject.")
            if len(subject) > 128 or any(ord(char) < 32 or ord(char) == 127 for char in subject):
                raise ValueError("API token subject must be at most 128 printable characters.")
            if policy_id and not re.fullmatch(r"[A-Z0-9._-]{1,64}", policy_id):
                raise ValueError("API token policy_id contains unsupported characters or exceeds 64 characters.")
            if environment == "production" and token:
                raise ValueError("Production API_TOKENS_JSON must contain SHA-256 token_hash entries and omit plaintext token fields.")
            if environment == "production" and not re.fullmatch(r"[0-9a-f]{64}", token_hash):
                raise ValueError("Production API_TOKENS_JSON must store SHA-256 token_hash values, never plaintext tokens.")
            if token_hash:
                if not re.fullmatch(r"[0-9a-f]{64}", token_hash):
                    raise ValueError("token_hash must be a 64-character SHA-256 hexadecimal digest.")
                registry_key = token_hash
            else:
                if environment == "production" or len(token) < 32:
                    raise ValueError("API tokens must be 32+ characters; plaintext tokens are allowed only outside production.")
                registry_key = token
            if role == "customer" and not policy_id:
                raise ValueError("Customer API tokens must include a policy_id.")
            if environment == "production":
                if not re.fullmatch(r"[A-Za-z0-9._-]{8,64}", token_id):
                    raise ValueError("Production API tokens require a unique token_id.")
                try:
                    expiry = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
                except ValueError as exc:
                    raise ValueError("Production API tokens require an ISO-8601 expires_at value.") from exc
                if expiry.tzinfo is None or expiry <= datetime.now(timezone.utc):
                    raise ValueError("Production API token expiry must be a future timezone-aware timestamp.")
                if expiry > datetime.now(timezone.utc) + timedelta(days=90):
                    raise ValueError("Production API tokens cannot expire more than 90 days in the future.")
            if registry_key in seen_tokens:
                raise ValueError("Duplicate API token configured.")
            seen_tokens.add(registry_key)
            if token_id:
                if token_id in seen_token_ids:
                    raise ValueError("Duplicate API token_id configured.")
                seen_token_ids.add(token_id)
            api_tokens.append({
                "token": token if not token_hash else "",
                "token_hash": token_hash,
                "token_id": token_id or ("legacy-" + str(len(api_tokens) + 1)),
                "role": role,
                "subject": subject,
                "policy_id": policy_id,
                "expires_at": expires_at,
            })
        if environment == "production" and component == "api" and not any(token["role"] == "admin" for token in api_tokens):
            raise ValueError("Production API_TOKENS_JSON must contain at least one admin token.")
        rate_limit_per_minute = int(_env_value("RATE_LIMIT_REQUESTS_PER_MINUTE", "120"))
        api_rate_limit_per_minute = int(_env_value("API_RATE_LIMIT_REQUESTS_PER_MINUTE", "240"))
        auth_failure_rate_limit_per_minute = int(_env_value("AUTH_FAILURE_RATE_LIMIT_PER_MINUTE", "20"))
        request_creation_rate_limit_per_minute = int(_env_value("REQUEST_CREATION_RATE_LIMIT_PER_MINUTE", "20"))
        intelligence_rate_limit_per_minute = int(_env_value("INTELLIGENCE_RATE_LIMIT_REQUESTS_PER_MINUTE", "30"))
        knowledge_ingest_rate_limit_per_hour = int(_env_value("KNOWLEDGE_INGEST_RATE_LIMIT_PER_HOUR", "2"))
        security_rate_limits = (rate_limit_per_minute, api_rate_limit_per_minute, auth_failure_rate_limit_per_minute, request_creation_rate_limit_per_minute, intelligence_rate_limit_per_minute, knowledge_ingest_rate_limit_per_hour)
        if environment == "production" and any(value <= 0 for value in security_rate_limits):
            raise ValueError("Production rate limits must be positive; zero disables a protection.")
        embedding_dimensions = int(os.getenv("EMBEDDING_DIMENSIONS", "384"))
        if embedding_dimensions != 384:
            raise ValueError("This Alembic schema is fixed at vector(384). Changing EMBEDDING_DIMENSIONS requires a dedicated schema migration and reindex.")
        embedding_provider_name = (
            embedding_provider_override or os.getenv("EMBEDDING_PROVIDER", "local")
        ).strip().lower()
        embedding_model_revision = os.getenv(
            "EMBEDDING_MODEL_REVISION",
            "1110a243fdf4706b3f48f1d95db1a4f5529b4d41",
        ).strip()
        if embedding_provider_name == "local" and not re.fullmatch(r"[0-9a-f]{40}", embedding_model_revision):
            raise ValueError(
                "EMBEDDING_MODEL_REVISION must be an immutable 40-character Hugging Face commit SHA "
                "when EMBEDDING_PROVIDER=local. A moving branch such as 'main' is not allowed."
            )

        return cls(
            host=os.getenv("APP_HOST", "127.0.0.1"),
            port=int(os.getenv("APP_PORT", "8000")),
            database_url=db_url,
            db_pool_size=int(os.getenv("DB_POOL_SIZE", "10")),
            db_max_overflow=int(os.getenv("DB_MAX_OVERFLOW", "20")),
            db_pool_timeout=int(os.getenv("DB_POOL_TIMEOUT", "30")),
            redis_url=redis_url_override or _env_value("REDIS_URL", "redis://localhost:6379/0"),
            redis_event_stream=os.getenv("REDIS_EVENT_STREAM", "rsa:events:v1"),
            redis_dlq_stream=os.getenv("REDIS_DLQ_STREAM", "rsa:events:dlq"),
            redis_consumer_group=os.getenv("REDIS_CONSUMER_GROUP", "rsa-intelligence-workers"),
            redis_consumer_name=os.getenv("REDIS_CONSUMER_NAME", "worker-1"),
            redis_cache_ttl_seconds=int(os.getenv("REDIS_CACHE_TTL_SECONDS", "15")),
            rate_limit_requests_per_minute=rate_limit_per_minute,
            outbox_poll_interval_seconds=float(os.getenv("OUTBOX_POLL_INTERVAL_SECONDS", "1.0")),
            outbox_batch_size=int(os.getenv("OUTBOX_BATCH_SIZE", "50")),
            outbox_max_backoff_seconds=int(os.getenv("OUTBOX_MAX_BACKOFF_SECONDS", "60")),
            worker_max_retries=int(os.getenv("WORKER_MAX_RETRIES", "5")),
            worker_autoclaim_idle_ms=int(os.getenv("WORKER_AUTOCLAIM_IDLE_MS", "30000")),
            embedding_provider=embedding_provider_name,
            embedding_model=os.getenv("EMBEDDING_MODEL", "sentence-transformers/all-MiniLM-L6-v2"),
            embedding_dimensions=int(os.getenv("EMBEDDING_DIMENSIONS", "384")),
            embedding_api_key=_env_value("EMBEDDING_API_KEY", ""),
            embedding_api_base_url=os.getenv("EMBEDDING_API_BASE_URL", "https://api.openai.com/v1"),
            llm_provider=(llm_provider_override or os.getenv("LLM_PROVIDER", "none")).strip().lower(),
            llm_model=os.getenv("LLM_MODEL", "gpt-4o-mini"),
            llm_api_key=_env_value("LLM_API_KEY", ""),
            llm_api_base_url=os.getenv("LLM_API_BASE_URL", "https://api.openai.com/v1"),
            llm_timeout_seconds=int(os.getenv("LLM_TIMEOUT_SECONDS", "20")),
            rag_min_similarity=float(os.getenv("RAG_MIN_SIMILARITY", "0.25")),
            allow_demo_reset=allow_reset,
            auth_enabled=auth_enabled,
            api_tokens=tuple(api_tokens),
            embedding_model_revision=embedding_model_revision,
            log_level=_env_value("LOG_LEVEL", "INFO").upper(),
            environment=environment,
            component=component,
            enable_hsts=_env_bool("ENABLE_HSTS", environment == "production"),
            api_rate_limit_requests_per_minute=api_rate_limit_per_minute,
            trusted_proxy_hops=trusted_proxy_hops,
            auth_failure_rate_limit_per_minute=auth_failure_rate_limit_per_minute,
            request_creation_rate_limit_per_minute=request_creation_rate_limit_per_minute,
            intelligence_rate_limit_per_minute=intelligence_rate_limit_per_minute,
            knowledge_ingest_rate_limit_per_hour=knowledge_ingest_rate_limit_per_hour,
        )
