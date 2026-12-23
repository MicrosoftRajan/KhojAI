#!/bin/sh
# Copies TLS material to a postgres-owned location with strict permissions (Postgres
# refuses a world-readable key), then hands over to the official entrypoint, which
# drops privileges to the postgres user.
#
# Logging must never contain document text. A rejected row is quoted in an error's DETAIL and
# COPY/JSON input in its CONTEXT; `terse` drops both. Bound parameters are never logged.
# SQL text is still logged on errors, so values must always be bound, never inlined.
set -eu
install -d -o postgres -g postgres -m 0700 /var/lib/postgresql/tls
install -o postgres -g postgres -m 0600 /tls-src/server.key /var/lib/postgresql/tls/server.key
install -o postgres -g postgres -m 0644 /tls-src/server.crt /var/lib/postgresql/tls/server.crt
install -o postgres -g postgres -m 0644 /tls-src/ca.crt /var/lib/postgresql/tls/ca.crt
exec docker-entrypoint.sh postgres \
  -c ssl=on \
  -c ssl_cert_file=/var/lib/postgresql/tls/server.crt \
  -c ssl_key_file=/var/lib/postgresql/tls/server.key \
  -c ssl_ca_file=/var/lib/postgresql/tls/ca.crt \
  -c ssl_min_protocol_version=TLSv1.2 \
  -c hba_file=/etc/postgresql/pg_hba.conf \
  -c password_encryption=scram-sha-256 \
  -c log_connections=on \
  -c log_statement=ddl \
  -c log_error_verbosity=terse \
  -c log_parameter_max_length=0 \
  -c log_parameter_max_length_on_error=0
