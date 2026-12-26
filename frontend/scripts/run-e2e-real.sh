#!/usr/bin/env bash
# Browser tests against the real containers (DEV/CI ONLY), in their own compose project,
# `patramiq_e2e`. Afterwards only that project's containers and volumes are removed.
# Prerequisites: uv; bash backend/scripts/dev_bootstrap.sh; npm ci; npx playwright install chromium
set -euo pipefail

FRONTEND="$(cd "$(dirname "$0")/.." && pwd)"
INFRA="$FRONTEND/../infrastructure"
export COMPOSE_PROJECT_NAME=patramiq_e2e
export COMPOSE_FILE="$INFRA/docker-compose.yml:$INFRA/docker-compose.e2e.yml"
export COMPOSE_PROFILES=processing,indexing
export PATRAMIQ_WEB_NET=10.213.1
(cd "$FRONTEND/../backend" && uv run python -m tests.tiny_model .cache/tiny-model/test--tiny/r1 384)
trap 'docker compose down -v --remove-orphans >/dev/null 2>&1 || true' EXIT

docker compose up -d --build --wait --wait-timeout 240
docker compose run --rm migrate
docker compose run --rm index-admin create --model me5-small
docker compose run --rm index-admin activate me5-small-v1 --allow-missing
cd "$FRONTEND"
npx playwright test --config playwright.real.config.ts "$@"
