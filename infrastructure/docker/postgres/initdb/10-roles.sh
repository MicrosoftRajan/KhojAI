#!/bin/sh
# Creates least-privilege roles on first database initialisation.
#   patramiq_migrator : owns the schema, runs Alembic migrations (DDL).
#   patramiq_app      : runtime role, DML only, not table owner (so RLS applies to it).
# Passwords are read from secret files and passed as psql variables (:'var' quoting),
# never interpolated into SQL text by the shell.
set -eu

MIGRATOR_PW="$(cat /run/secrets/pg_migrator_password)"
APP_PW="$(cat /run/secrets/patramiq_db_password)"

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres \
  -v migrator_pw="$MIGRATOR_PW" -v app_pw="$APP_PW" <<'SQL'
CREATE ROLE patramiq_migrator LOGIN PASSWORD :'migrator_pw' NOSUPERUSER NOCREATEDB NOCREATEROLE;
CREATE ROLE patramiq_app      LOGIN PASSWORD :'app_pw'      NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT;
CREATE DATABASE patramiq OWNER patramiq_migrator;
REVOKE ALL ON DATABASE patramiq FROM PUBLIC;
GRANT CONNECT, TEMPORARY ON DATABASE patramiq TO patramiq_app;
GRANT CONNECT, TEMPORARY ON DATABASE patramiq TO patramiq_migrator;
-- Application roles have no business in the maintenance/template databases.
REVOKE CONNECT ON DATABASE postgres FROM PUBLIC;
REVOKE CONNECT ON DATABASE template1 FROM PUBLIC;
SQL

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname patramiq <<'SQL'
REVOKE ALL ON SCHEMA public FROM PUBLIC;
ALTER SCHEMA public OWNER TO patramiq_migrator;
GRANT USAGE ON SCHEMA public TO patramiq_app;
-- Objects created later by the migrator are usable (DML only) by the app role.
ALTER DEFAULT PRIVILEGES FOR ROLE patramiq_migrator IN SCHEMA public
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO patramiq_app;
ALTER DEFAULT PRIVILEGES FOR ROLE patramiq_migrator IN SCHEMA public
  GRANT USAGE, SELECT ON SEQUENCES TO patramiq_app;
SQL
