#!/bin/sh
# Lets the processing services log in, each with its own password (TLS + SCRAM, pg_hba.conf):
#   patramiq_worker  : ingestion worker
#   patramiq_broker  : storage broker
#   patramiq_indexer : indexer
#
# Idempotent; also how a password is changed. Runs on first database initialisation. For an
# existing database, run once after `dev_bootstrap.sh` and restarting postgres:
#   docker compose -f infrastructure/docker-compose.yml exec -u postgres postgres \
#     sh /docker-entrypoint-initdb.d/40-service-logins.sh
set -eu

for name in worker broker indexer; do
  pw="$(cat "/run/secrets/patramiq_${name}_db_password")"
  [ -n "$pw" ] || { echo "empty password for $name" >&2; exit 1; }
  # Statement logging would write the password to the server log; psql hashes nothing here.
  psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres \
    -v role="patramiq_${name}" -v pw="$pw" <<'SQL'
SET log_statement = 'none';
SET log_min_error_statement = 'panic';
ALTER ROLE :"role" LOGIN PASSWORD :'pw' CONNECTION LIMIT 20;
SQL
done
