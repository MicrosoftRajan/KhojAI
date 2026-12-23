#!/usr/bin/env bash
# Proves the PDF probe's isolation in real Linux containers (DEV/CI ONLY).
# Uses its own compose project, `patramiq_sandbox`, and removes only that project's
# containers and volumes afterwards. Needs outbound internet for one positive control.
# Prerequisite: bash backend/scripts/dev_bootstrap.sh
set -euo pipefail

BACKEND="$(cd "$(dirname "$0")/.." && pwd)"
INFRA="$BACKEND/../infrastructure"
export COMPOSE_PROJECT_NAME=patramiq_sandbox
export COMPOSE_FILE="$INFRA/docker-compose.yml:$INFRA/docker-compose.sandbox.yml"
trap 'docker compose down -v --remove-orphans >/dev/null 2>&1 || true' EXIT

docker compose up -d --build --wait --wait-timeout 240
docker compose run --rm migrate
cd "$BACKEND"
uv run pytest -q -m sandbox "$@"
