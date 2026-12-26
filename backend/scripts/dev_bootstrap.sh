#!/usr/bin/env bash
# Generates LOCAL DEVELOPMENT ONLY secrets and TLS material for docker compose.
#   infrastructure/secrets/*        random passwords/keys (mode 600, gitignored)
#   infrastructure/docker/certs/*   dev CA + Postgres server cert (gitignored)
# Idempotent: existing files are kept, except Qdrant tokens close to expiry, which are renewed
# (then restart the api container). Never use these for staging/production.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
SECRETS="$ROOT/infrastructure/secrets"
CERTS="$ROOT/infrastructure/docker/certs"
umask 077
mkdir -p "$SECRETS" "$CERTS"

gen_secret() {
  local f="$SECRETS/$1"
  if [[ ! -s "$f" ]]; then
    # URL-safe random value, no trailing newline.
    openssl rand -base64 48 | tr -d '\n/+=' | head -c 40 > "$f"
    echo "created secret: $1"
  fi
}

gen_secret pg_superuser_password
gen_secret pg_migrator_password
gen_secret patramiq_db_password
gen_secret patramiq_worker_db_password
gen_secret patramiq_broker_db_password
gen_secret patramiq_indexer_db_password
gen_secret patramiq_qdrant_api_key
gen_secret patramiq_qdrant_jwt_secret
gen_secret patramiq_identifier_hash_key

# Yours to fill in. Empty: everything works except answering questions.
if [[ ! -e "$SECRETS/patramiq_anthropic_api_key" ]]; then
  : > "$SECRETS/patramiq_anthropic_api_key"
  echo "created empty secret: patramiq_anthropic_api_key (put your Anthropic API key in it)"
fi

# Only for docker-compose.patram.yml.
if [[ ! -e "$SECRETS/patramiq_patram_api_key" ]]; then
  : > "$SECRETS/patramiq_patram_api_key"
  echo "created empty secret: patramiq_patram_api_key (put your Patram API key in it)"
fi

# What the API gets instead of Qdrant's admin key: read-only, one collection, 90 days.
python3 "$ROOT/backend/scripts/mint_qdrant_token.py" --keep-valid \
  --secret-file "$SECRETS/patramiq_qdrant_jwt_secret" --out "$SECRETS/patramiq_qdrant_api_token" \
  --access r --collection chunks__me5-small__d384__v1
# The indexer's: also writes points, still cannot create or drop a collection.
python3 "$ROOT/backend/scripts/mint_qdrant_token.py" --keep-valid \
  --secret-file "$SECRETS/patramiq_qdrant_jwt_secret" \
  --out "$SECRETS/patramiq_qdrant_indexer_token" \
  --access rw --collection chunks__me5-small__d384__v1

# JWT key ring: {"<kid>": "<base64url 32 random bytes>"}. Rotate by adding a new kid and
# setting PATRAMIQ_JWT_ACTIVE_KID; drop the old kid after one access-token TTL.
if [[ ! -s "$SECRETS/patramiq_jwt_signing_keys" ]]; then
  key="$(openssl rand -base64 32 | tr -d '\n=' | tr '/+' '_-')"
  printf '{"dev1": "%s"}' "$key" > "$SECRETS/patramiq_jwt_signing_keys"
  unset key
  echo "created secret: patramiq_jwt_signing_keys"
fi

if [[ ! -s "$CERTS/server.crt" ]]; then
  openssl req -x509 -new -nodes -newkey rsa:3072 -days 365 -sha256 \
    -subj "/CN=PatramIQ Dev CA" -keyout "$CERTS/ca.key" -out "$CERTS/ca.crt" 2>/dev/null
  openssl req -new -nodes -newkey rsa:3072 -sha256 \
    -subj "/CN=postgres" -keyout "$CERTS/server.key" -out "$CERTS/server.csr" 2>/dev/null
  printf 'subjectAltName=DNS:postgres,DNS:localhost,IP:127.0.0.1\nextendedKeyUsage=serverAuth\n' \
    > "$CERTS/server.ext"
  openssl x509 -req -in "$CERTS/server.csr" -CA "$CERTS/ca.crt" -CAkey "$CERTS/ca.key" \
    -CAcreateserial -days 365 -sha256 -extfile "$CERTS/server.ext" -out "$CERTS/server.crt" 2>/dev/null
  rm -f "$CERTS/server.csr" "$CERTS/server.ext"
  # Container processes (postgres start script, api uid 10001) must read these; the key is
  # re-installed with 0600 inside the postgres container. The CA private key stays 600.
  chmod 644 "$CERTS/ca.crt" "$CERTS/server.crt" "$CERTS/server.key"
  echo "created dev CA and postgres server certificate"
fi

# Docker Desktop bind mounts keep host modes; secrets must be readable by container users.
chmod 644 "$SECRETS"/*
echo "done. secrets: $SECRETS  certs: $CERTS"
