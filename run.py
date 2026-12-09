#!/usr/bin/env python3
"""Local development runner for the ACKO Roadside Assistance Neon platform."""
from __future__ import annotations

import logging

from werkzeug.serving import run_simple

from app.api.http_app import create_app
from app.config import Settings


def main() -> None:
    settings = Settings.from_env()
    logging.basicConfig(
        level=getattr(logging, settings.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    app = create_app(settings=settings, bootstrap_seed=False)
    print(f"ACKO Roadside Assistance Neon listening on http://{settings.host}:{settings.port}")
    run_simple(
        hostname=settings.host,
        port=settings.port,
        application=app,
        use_reloader=False,
        threaded=True,
    )


if __name__ == "__main__":
    main()
