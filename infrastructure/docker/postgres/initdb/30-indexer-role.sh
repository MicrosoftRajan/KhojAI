#!/bin/sh
# Role for chunking and vector indexing (migration 0006 grants its privileges):
#   patramiq_indexer : reads the extracted content and writes the chunks of the one document
#                      whose live lease it holds. No access to files, jobs or users.
# Created WITHOUT login: credentials are added when the indexer service exists.
#
# Idempotent. Runs on first database initialisation. For an existing database, run once
# before migrating to 0006 (the migrator cannot create roles):
#   docker compose -f infrastructure/docker-compose.yml exec -u postgres postgres \
#     sh /docker-entrypoint-initdb.d/30-indexer-role.sh
set -eu

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres <<'SQL'
SELECT 'CREATE ROLE patramiq_indexer NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT'
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'patramiq_indexer')
\gexec
GRANT CONNECT ON DATABASE patramiq TO patramiq_indexer;
SQL
