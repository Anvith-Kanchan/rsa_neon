"""Production WSGI entrypoint for Gunicorn / uWSGI."""
from __future__ import annotations

import logging

from app.api.http_app import create_app
from app.config import Settings

settings = Settings.from_env()
logging.basicConfig(
    level=getattr(logging, settings.log_level, logging.INFO),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)

app = create_app(settings=settings, bootstrap_seed=False)
