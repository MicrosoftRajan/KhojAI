#!/bin/sh
# Loads the Qdrant API key from a Docker secret file (Qdrant only reads env vars) and
# starts the server. The key never appears in compose files or `docker inspect`.
set -eu
QDRANT__SERVICE__API_KEY="$(cat /run/secrets/patramiq_qdrant_api_key)"
export QDRANT__SERVICE__API_KEY
exec ./entrypoint.sh "$@"
