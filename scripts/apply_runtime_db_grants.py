from __future__ import annotations

"""Apply separate least-privilege grants to the API and background services."""

from sqlalchemy import create_engine, text

from app.config import Settings


GRANT_STATEMENTS = (
    # HTTP API: request lifecycle, audit history, idempotency, outbox creation and RAG ingestion.
    "GRANT SELECT ON policies, service_partners, partner_pincodes, partner_services TO rsa_api_runtime",
    "GRANT SELECT, INSERT, UPDATE ON assistance_requests TO rsa_api_runtime",
    "GRANT SELECT, INSERT ON request_status_history TO rsa_api_runtime",
    "GRANT SELECT, INSERT ON idempotency_keys TO rsa_api_runtime",
    "GRANT SELECT, INSERT ON event_outbox TO rsa_api_runtime",
    "GRANT SELECT, INSERT, UPDATE, DELETE ON knowledge_chunks TO rsa_api_runtime",
    "GRANT USAGE, SELECT ON SEQUENCE request_status_history_id_seq TO rsa_api_runtime",
    # Outbox publisher: may lease and update outbox rows; cannot read customer records.
    "GRANT SELECT, UPDATE ON event_outbox TO rsa_outbox_runtime",
    # Intelligence worker: reads only source request/history data and writes indexing/receipt state.
    "GRANT SELECT ON assistance_requests, request_status_history TO rsa_event_worker_runtime",
    "GRANT SELECT, INSERT ON processed_events TO rsa_event_worker_runtime",
    "GRANT SELECT, INSERT, UPDATE, DELETE ON knowledge_chunks TO rsa_event_worker_runtime",
)


def main() -> int:
    settings = Settings.from_env()
    engine = create_engine(settings.database_url, pool_pre_ping=True)
    try:
        with engine.begin() as conn:
            for statement in GRANT_STATEMENTS:
                conn.execute(text(statement))
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
