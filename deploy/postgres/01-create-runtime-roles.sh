#!/bin/sh
set -eu

api_password="$(cat /run/secrets/rsa_api_db_password)"
outbox_password="$(cat /run/secrets/rsa_outbox_db_password)"
event_worker_password="$(cat /run/secrets/rsa_event_worker_db_password)"
migrator_password="$(cat /run/secrets/rsa_migrator_db_password)"

psql --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
  --set=ON_ERROR_STOP=1 \
  --set=api_password="$api_password" \
  --set=outbox_password="$outbox_password" \
  --set=event_worker_password="$event_worker_password" \
  --set=migrator_password="$migrator_password" <<'SQL'
SELECT format('CREATE ROLE rsa_api_runtime NOLOGIN')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'rsa_api_runtime') \gexec
SELECT format('CREATE ROLE rsa_outbox_runtime NOLOGIN')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'rsa_outbox_runtime') \gexec
SELECT format('CREATE ROLE rsa_event_worker_runtime NOLOGIN')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'rsa_event_worker_runtime') \gexec

SELECT format('CREATE ROLE rsa_migrator LOGIN PASSWORD %L', :'migrator_password')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'rsa_migrator') \gexec
SELECT format('CREATE ROLE rsa_api LOGIN PASSWORD %L', :'api_password')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'rsa_api') \gexec
SELECT format('CREATE ROLE rsa_outbox LOGIN PASSWORD %L', :'outbox_password')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'rsa_outbox') \gexec
SELECT format('CREATE ROLE rsa_event_worker LOGIN PASSWORD %L', :'event_worker_password')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'rsa_event_worker') \gexec

GRANT rsa_api_runtime TO rsa_api;
GRANT rsa_outbox_runtime TO rsa_outbox;
GRANT rsa_event_worker_runtime TO rsa_event_worker;
-- Runtime login identities must not retain PostgreSQL's default SUPERUSER or
-- CREATEDB/CREATEROLE attributes from any pre-existing volume/bootstrap state.
ALTER ROLE rsa_api NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;
ALTER ROLE rsa_outbox NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;
ALTER ROLE rsa_event_worker NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;
ALTER ROLE rsa_migrator NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;
REVOKE CONNECT, TEMP ON DATABASE rsa_neon FROM PUBLIC;
GRANT CONNECT ON DATABASE rsa_neon TO rsa_migrator, rsa_api_runtime, rsa_outbox_runtime, rsa_event_worker_runtime;
REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO rsa_api_runtime, rsa_outbox_runtime, rsa_event_worker_runtime;
GRANT ALL PRIVILEGES ON SCHEMA public TO rsa_migrator;
CREATE EXTENSION IF NOT EXISTS vector;

ALTER DEFAULT PRIVILEGES FOR ROLE rsa_migrator IN SCHEMA public
  GRANT USAGE, SELECT ON SEQUENCES TO rsa_api_runtime;
ALTER ROLE rsa_migrator SET search_path = public;
ALTER ROLE rsa_api SET search_path = public;
ALTER ROLE rsa_outbox SET search_path = public;
ALTER ROLE rsa_event_worker SET search_path = public;
SQL

unset api_password outbox_password event_worker_password migrator_password
