#!/bin/sh
# Loads Qdrant credentials from Docker secret files (Qdrant only reads env vars) and starts
# the server. They never appear in compose files or `docker inspect`.
#   api key    : full admin. Only this container and one-shot operations commands get it.
#   jwt secret : signs collection-scoped tokens (backend/scripts/mint_qdrant_token.py). Kept
#                separate so that a client's token cannot be used to guess the admin key.
set -eu
QDRANT__SERVICE__API_KEY="$(cat /run/secrets/patramiq_qdrant_api_key)"
QDRANT__SERVICE__JWT_SECRET="$(cat /run/secrets/patramiq_qdrant_jwt_secret)"
# An empty value would silently turn authentication off.
[ -n "$QDRANT__SERVICE__API_KEY" ] && [ -n "$QDRANT__SERVICE__JWT_SECRET" ] || {
  echo "qdrant: empty api key or jwt secret" >&2
  exit 1
}
export QDRANT__SERVICE__API_KEY QDRANT__SERVICE__JWT_SECRET
export QDRANT__SERVICE__JWT_RBAC=true
# Without this, Qdrant treats a token that has no `access` claim as an admin.
export QDRANT__SERVICE__JWT_REQUIRE_ACCESS_CLAIM=true
exec ./entrypoint.sh "$@"
