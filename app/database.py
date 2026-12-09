"""Compatibility facade exposing PostgresDatabase as Database."""
from __future__ import annotations

from app.infrastructure.postgres.connection import (
    PostgresDatabase as Database,
    to_iso_z,
    utc_now,
    utc_now_iso,
)

__all__ = ["Database", "to_iso_z", "utc_now", "utc_now_iso"]
