#!/bin/sh
set -eu

api_password="$(cat /run/secrets/rsa_api_db_password)"
worker_password="$(cat /run/secrets/rsa_worker_db_password)"
migrator_password="$(cat /run/secrets/rsa_migrator_db_password)"

psql --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
  --set=ON_ERROR_STOP=1 \
  --set=api_password="$api_password" \
  --set=worker_password="$worker_password" \
  --set=migrator_password="$migrator_password" <<'SQL'
SELECT format('CREATE ROLE rsa_api_runtime NOLOGIN')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'rsa_api_runtime') \gexec
SELECT format('CREATE ROLE rsa_worker_runtime NOLOGIN')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'rsa_worker_runtime') \gexec

SELECT format('CREATE ROLE rsa_migrator LOGIN PASSWORD %L', :'migrator_password')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'rsa_migrator') \gexec
SELECT format('CREATE ROLE rsa_api LOGIN PASSWORD %L', :'api_password')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'rsa_api') \gexec
SELECT format('CREATE ROLE rsa_worker LOGIN PASSWORD %L', :'worker_password')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'rsa_worker') \gexec

GRANT rsa_api_runtime TO rsa_api;
GRANT rsa_worker_runtime TO rsa_worker;
REVOKE CONNECT, TEMP ON DATABASE rsa_neon FROM PUBLIC;
GRANT CONNECT ON DATABASE rsa_neon TO rsa_migrator, rsa_api_runtime, rsa_worker_runtime;
REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO rsa_api_runtime, rsa_worker_runtime;
GRANT ALL PRIVILEGES ON SCHEMA public TO rsa_migrator;
CREATE EXTENSION IF NOT EXISTS vector;

ALTER DEFAULT PRIVILEGES FOR ROLE rsa_migrator IN SCHEMA public
  GRANT USAGE, SELECT ON SEQUENCES TO rsa_api_runtime;
ALTER ROLE rsa_migrator SET search_path = public;
ALTER ROLE rsa_api SET search_path = public;
ALTER ROLE rsa_worker SET search_path = public;
SQL

unset api_password worker_password migrator_password
