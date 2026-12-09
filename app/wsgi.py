"""Production WSGI entrypoint for Gunicorn / uWSGI."""
from __future__ import annotations

import logging

from werkzeug.middleware.proxy_fix import ProxyFix

from app.api.http_app import create_app
from app.config import Settings

settings = Settings.from_env()
logging.basicConfig(
    level=getattr(logging, settings.log_level, logging.INFO),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)

application = create_app(settings=settings, bootstrap_seed=False)
# Trust only the configured number of ingress hops. The ingress must overwrite
# X-Forwarded-For/X-Forwarded-Proto rather than append untrusted client values.
app = ProxyFix(
    application,
    x_for=settings.trusted_proxy_hops,
    x_proto=settings.trusted_proxy_hops,
    x_host=0,
    x_port=0,
    x_prefix=0,
)
