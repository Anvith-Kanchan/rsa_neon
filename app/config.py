from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    host: str
    port: int
    db_path: str
    allow_demo_reset: bool
    log_level: str

    @classmethod
    def from_env(cls, db_path_override: str | None = None) -> "Settings":
        default_db = str(Path(__file__).resolve().parent.parent / "data" / "roadside_assist.db")
        db_path = db_path_override or os.getenv("DB_PATH", default_db)
        return cls(
            host=os.getenv("APP_HOST", "127.0.0.1"),
            port=int(os.getenv("APP_PORT", "8000")),
            db_path=db_path,
            allow_demo_reset=os.getenv("ALLOW_DEMO_RESET", "true").lower() in {"1", "true", "yes"},
            log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
        )
