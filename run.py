from __future__ import annotations

import argparse
import logging

from werkzeug.serving import run_simple

from app.api.routes import create_app
from app.config import Settings
from app.seed import reset_to_seed_data


def main() -> None:
    parser = argparse.ArgumentParser(description="ACKO Roadside Assist Server")
    parser.add_argument("--host", default=None, help="Bind host (default: APP_HOST or 127.0.0.1)")
    parser.add_argument("--port", type=int, default=None, help="Bind port (default: APP_PORT or 8000)")
    parser.add_argument("--db-path", default=None, help="Path to SQLite database file")
    parser.add_argument(
        "--reset-seed",
        action="store_true",
        help="Reset database to canonical seed data before starting",
    )
    args = parser.parse_args()

    settings = Settings.from_env(db_path_override=args.db_path)
    logging.basicConfig(
        level=getattr(logging, settings.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )

    wsgi_app = create_app(db_path=settings.db_path)
    if args.reset_seed:
        reset_to_seed_data(wsgi_app.db)
        logging.info("Database reset to canonical seed data.")

    host = args.host or settings.host
    port = args.port or settings.port
    logging.info("Starting ACKO Roadside Assist at http://%s:%s (db=%s)", host, port, settings.db_path)
    run_simple(host, port, wsgi_app, use_debugger=False, use_reloader=False, threaded=True)


if __name__ == "__main__":
    main()
