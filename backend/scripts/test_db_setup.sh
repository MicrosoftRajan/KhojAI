#!/usr/bin/env bash
# (Re)creates the disposable test database `patramiq_test` in the compose Postgres,
# mirroring the production schema ownership/privilege model:
#   - owned by patramiq_migrator (runs migrations)
#   - patramiq_app may CONNECT and USE the schema; table grants come from migrations
# Uses the container's local peer auth as the postgres OS user; no password involved.
# DEV/CI ONLY. Refuses to touch any database other than patramiq_test.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
DB="patramiq_test"
COMPOSE=(docker compose -f "$ROOT/infrastructure/docker-compose.yml")

"${COMPOSE[@]}" exec -T -u postgres postgres psql -v ON_ERROR_STOP=1 -U postgres -d postgres <<SQL
DROP DATABASE IF EXISTS ${DB} WITH (FORCE);
CREATE DATABASE ${DB} OWNER patramiq_migrator;
REVOKE ALL ON DATABASE ${DB} FROM PUBLIC;
GRANT CONNECT, TEMPORARY ON DATABASE ${DB} TO patramiq_app, patramiq_migrator;
SQL

"${COMPOSE[@]}" exec -T -u postgres postgres psql -v ON_ERROR_STOP=1 -U postgres -d "${DB}" <<'SQL'
REVOKE ALL ON SCHEMA public FROM PUBLIC;
ALTER SCHEMA public OWNER TO patramiq_migrator;
GRANT USAGE ON SCHEMA public TO patramiq_app;
SQL

echo "test database ${DB} ready"
