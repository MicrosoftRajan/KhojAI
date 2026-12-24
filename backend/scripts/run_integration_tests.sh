#!/usr/bin/env bash
# Runs the integration suite against the compose stack (DEV/CI ONLY).
# Prerequisites:
#   bash backend/scripts/dev_bootstrap.sh
#   docker compose -f infrastructure/docker-compose.yml -f infrastructure/docker-compose.test.yml up -d --build --wait
# Steps: recreate patramiq_test -> alembic upgrade head (migrator role) -> pytest -m integration
# Secrets are read from the gitignored dev secret files and passed via the environment.
set -euo pipefail

BACKEND="$(cd "$(dirname "$0")/.." && pwd)"
ROOT="$(cd "$BACKEND/.." && pwd)"
SECRETS="$ROOT/infrastructure/secrets"

export PATRAMIQ_IT_REQUIRED=1
export PATRAMIQ_IT_DB_HOST=localhost
export PATRAMIQ_IT_DB_PORT=55432
export PATRAMIQ_IT_DB_NAME=patramiq_test
export PATRAMIQ_IT_DB_CA="$ROOT/infrastructure/docker/certs/ca.crt"
PATRAMIQ_IT_APP_DB_PASSWORD="$(cat "$SECRETS/patramiq_db_password")"
PATRAMIQ_MIGRATOR_DB_PASSWORD="$(cat "$SECRETS/pg_migrator_password")"
export PATRAMIQ_IT_APP_DB_PASSWORD PATRAMIQ_MIGRATOR_DB_PASSWORD
# The disposable `qdrant-test` of docker-compose.test.yml, never the stack's own Qdrant.
export PATRAMIQ_IT_QDRANT_URL=http://127.0.0.1:56333
PATRAMIQ_IT_QDRANT_KEY="$(cat "$SECRETS/patramiq_qdrant_api_key")"
export PATRAMIQ_IT_QDRANT_KEY

# Settings consumed by Alembic (MigrationSettings) for the test database.
export PATRAMIQ_DB_HOST="$PATRAMIQ_IT_DB_HOST" PATRAMIQ_DB_PORT="$PATRAMIQ_IT_DB_PORT"
export PATRAMIQ_DB_NAME="$PATRAMIQ_IT_DB_NAME" PATRAMIQ_DB_SSL_ROOT_CERT="$PATRAMIQ_IT_DB_CA"

bash "$BACKEND/scripts/test_db_setup.sh"
cd "$BACKEND"
uv run alembic upgrade head
uv run pytest -q -m integration "$@"
