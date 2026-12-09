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
        raw_db_url = database_url_override or os.getenv(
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
            else os.getenv("ALLOW_DEMO_RESET", "false").lower() in {"1", "true", "yes"}
        )
        auth_enabled = os.getenv("AUTH_ENABLED", "true").lower() in {"1", "true", "yes"}
        token_payload = os.getenv("API_TOKENS_JSON", "").strip()
        try:
            decoded_tokens = json.loads(token_payload) if token_payload else {"tokens": []}
        except json.JSONDecodeError as exc:
            raise ValueError("API_TOKENS_JSON must contain valid JSON.") from exc
        raw_tokens = decoded_tokens.get("tokens", []) if isinstance(decoded_tokens, dict) else None
        if not isinstance(raw_tokens, list):
            raise ValueError("API_TOKENS_JSON must be an object containing a tokens array.")
        api_tokens: list[dict[str, str]] = []
        seen_tokens: set[str] = set()
        for item in raw_tokens:
            if not isinstance(item, dict):
                raise ValueError("Each API token entry must be a JSON object.")
            token = str(item.get("token", ""))
            role = str(item.get("role", "")).lower()
            subject = str(item.get("subject", "")).strip()
            policy_id = str(item.get("policy_id", "")).strip().upper()
            if len(token) < 32 or role not in {"admin", "dispatcher", "customer"} or not subject:
                raise ValueError("API tokens require a 32+ character token, valid role, and subject.")
            if role == "customer" and not policy_id:
                raise ValueError("Customer API tokens must include a policy_id.")
            if token in seen_tokens:
                raise ValueError("Duplicate API token configured.")
            seen_tokens.add(token)
            api_tokens.append({"token": token, "role": role, "subject": subject, "policy_id": policy_id})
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
            host=os.getenv("APP_HOST", "0.0.0.0"),
            port=int(os.getenv("APP_PORT", "8000")),
            database_url=db_url,
            db_pool_size=int(os.getenv("DB_POOL_SIZE", "10")),
            db_max_overflow=int(os.getenv("DB_MAX_OVERFLOW", "20")),
            db_pool_timeout=int(os.getenv("DB_POOL_TIMEOUT", "30")),
            redis_url=redis_url_override or os.getenv("REDIS_URL", "redis://localhost:6379/0"),
            redis_event_stream=os.getenv("REDIS_EVENT_STREAM", "rsa:events:v1"),
            redis_dlq_stream=os.getenv("REDIS_DLQ_STREAM", "rsa:events:dlq"),
            redis_consumer_group=os.getenv("REDIS_CONSUMER_GROUP", "rsa-intelligence-workers"),
            redis_consumer_name=os.getenv("REDIS_CONSUMER_NAME", "worker-1"),
            redis_cache_ttl_seconds=int(os.getenv("REDIS_CACHE_TTL_SECONDS", "15")),
            rate_limit_requests_per_minute=int(os.getenv("RATE_LIMIT_REQUESTS_PER_MINUTE", "120")),
            outbox_poll_interval_seconds=float(os.getenv("OUTBOX_POLL_INTERVAL_SECONDS", "1.0")),
            outbox_batch_size=int(os.getenv("OUTBOX_BATCH_SIZE", "50")),
            outbox_max_backoff_seconds=int(os.getenv("OUTBOX_MAX_BACKOFF_SECONDS", "60")),
            worker_max_retries=int(os.getenv("WORKER_MAX_RETRIES", "5")),
            worker_autoclaim_idle_ms=int(os.getenv("WORKER_AUTOCLAIM_IDLE_MS", "30000")),
            embedding_provider=embedding_provider_name,
            embedding_model=os.getenv("EMBEDDING_MODEL", "sentence-transformers/all-MiniLM-L6-v2"),
            embedding_dimensions=int(os.getenv("EMBEDDING_DIMENSIONS", "384")),
            embedding_api_key=os.getenv("EMBEDDING_API_KEY", ""),
            embedding_api_base_url=os.getenv("EMBEDDING_API_BASE_URL", "https://api.openai.com/v1"),
            llm_provider=(llm_provider_override or os.getenv("LLM_PROVIDER", "none")).strip().lower(),
            llm_model=os.getenv("LLM_MODEL", "gpt-4o-mini"),
            llm_api_key=os.getenv("LLM_API_KEY", ""),
            llm_api_base_url=os.getenv("LLM_API_BASE_URL", "https://api.openai.com/v1"),
            llm_timeout_seconds=int(os.getenv("LLM_TIMEOUT_SECONDS", "20")),
            rag_min_similarity=float(os.getenv("RAG_MIN_SIMILARITY", "0.25")),
            allow_demo_reset=allow_reset,
            auth_enabled=auth_enabled,
            api_tokens=tuple(api_tokens),
            embedding_model_revision=embedding_model_revision,
            log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
        )
