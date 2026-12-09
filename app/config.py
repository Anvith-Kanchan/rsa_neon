from __future__ import annotations

import os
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
            else os.getenv("ALLOW_DEMO_RESET", "true").lower() in {"1", "true", "yes"}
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
            embedding_provider=(embedding_provider_override or os.getenv("EMBEDDING_PROVIDER", "local")).strip().lower(),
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
            log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
        )
