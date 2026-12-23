#!/bin/sh
# Roles for document processing (migration 0005 grants their privileges):
#   patramiq_worker : runs jobs; every row it can see or write is bound to its live lease.
#   patramiq_broker : may only ask which stored file a live lease covers.
# Created WITHOUT login: credentials are added when those services exist.
#
# Idempotent. Runs on first database initialisation. For an existing database, run once
# before migrating to 0005 (the migrator cannot create roles):
#   docker compose -f infrastructure/docker-compose.yml exec -u postgres postgres \
#     sh /docker-entrypoint-initdb.d/20-processing-roles.sh
set -eu

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres <<'SQL'
SELECT format('CREATE ROLE %I NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT', r)
FROM unnest(ARRAY['patramiq_worker', 'patramiq_broker']) AS r
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r)
\gexec
GRANT CONNECT ON DATABASE patramiq TO patramiq_worker, patramiq_broker;
SQL
