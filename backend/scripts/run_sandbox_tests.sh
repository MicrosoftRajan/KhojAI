#!/usr/bin/env bash
# Proves the isolation of every service that handles documents, in real Linux containers (DEV/CI ONLY).
# Uses its own compose project, `patramiq_sandbox`, and removes only that project's
# containers and volumes afterwards. Needs outbound internet for one positive control.
# Prerequisite: bash backend/scripts/dev_bootstrap.sh
set -euo pipefail

BACKEND="$(cd "$(dirname "$0")/.." && pwd)"
INFRA="$BACKEND/../infrastructure"
export COMPOSE_PROJECT_NAME=patramiq_sandbox
export COMPOSE_FILE="$INFRA/docker-compose.yml:$INFRA/docker-compose.sandbox.yml"
export COMPOSE_PROFILES=processing,indexing
export PATRAMIQ_WEB_NET=10.213.2 # next to a running development stack
# A tiny real ONNX model in place of the 470 MB one; see tests/sandbox/tiny_start.py.
(cd "$BACKEND" && uv run python -m tests.tiny_model .cache/tiny-model/test--tiny/r1 384)
trap 'docker compose down -v --remove-orphans >/dev/null 2>&1 || true' EXIT

docker compose up -d --build --wait --wait-timeout 240
docker compose run --rm migrate
cd "$BACKEND"
uv run pytest -q -m sandbox "$@"
