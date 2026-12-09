from __future__ import annotations

import logging
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Iterator

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.pool import QueuePool

from app.config import normalize_database_url

logger = logging.getLogger("acko.postgres")


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def to_iso_z(value: datetime | str | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def utc_now_iso() -> str:
    return to_iso_z(utc_now()) or ""


class PostgresDatabase:
    """Authoritative PostgreSQL persistence manager using SQLAlchemy 2.x Core + psycopg 3."""

    def __init__(
        self,
        database_url: str,
        *,
        pool_size: int = 10,
        max_overflow: int = 20,
        pool_timeout: int = 30,
    ) -> None:
        self.database_url = normalize_database_url(database_url)
        self.engine: Engine = create_engine(
            self.database_url,
            poolclass=QueuePool,
            pool_size=pool_size,
            max_overflow=max_overflow,
            pool_timeout=pool_timeout,
            pool_pre_ping=True,
            future=True,
        )
        self._register_pgvector_listener()

    def _register_pgvector_listener(self) -> None:
        try:
            from pgvector.psycopg import register_vector
        except ImportError:
            return

        @event.listens_for(self.engine, "connect")
        def _on_connect(dbapi_connection, _connection_record) -> None:
            try:
                register_vector(dbapi_connection)
            except Exception:
                pass

    @contextmanager
    def read_connection(self) -> Iterator[Connection]:
        with self.engine.connect() as conn:
            yield conn

    @contextmanager
    def write_transaction(self) -> Iterator[Connection]:
        with self.engine.begin() as conn:
            yield conn

    def ping(self) -> bool:
        try:
            with self.read_connection() as conn:
                val = conn.execute(text("SELECT 1")).scalar()
                return val == 1
        except Exception as exc:
            logger.warning("PostgreSQL health ping failed: %s", exc)
            return False

    def has_pgvector(self) -> bool:
        try:
            with self.read_connection() as conn:
                val = conn.execute(
                    text("SELECT EXISTS(SELECT 1 FROM pg_extension WHERE extname = 'vector')")
                ).scalar()
                return bool(val)
        except Exception:
            return False

    def close(self) -> None:
        self.engine.dispose()
