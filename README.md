# PatramIQ

Structure-aware, multilingual (English / Hindi / Hinglish) document intelligence and question answering. PatramIQ turns uploaded PDFs into page-cited, grounded answers, and abstains when the evidence is insufficient.

**Status (26 December 2026):** the backend is built up to question answering (milestones 6.1 to 6.5), and so is the web frontend ([validation report](docs/frontend-validation.md)). Not done yet: any measurement of quality. Patram 1.5 is connected through an [overlay](docs/processing.md#patram); without it the text of documents is made up. See [docs/architecture.md](docs/architecture.md) for the architecture, threat model and roadmap.

## Repository layout

```
backend/          FastAPI service (app/), tests/, scripts/, Dockerfile
frontend/         React single-page app (Vite, TypeScript), tests/
infrastructure/   docker-compose.yml and container config (Postgres TLS + roles, Qdrant)
docs/             Architecture and decisions
.github/workflows CI: lint, types, SAST, tests, dependency audit, secret scan, image scan
```

## Local development

Requirements: [uv](https://docs.astral.sh/uv/), Docker with Compose v2.

```bash
cd backend
uv sync                      # Python 3.12 venv from uv.lock
uv run pytest                # unit + security tests (no Docker needed)
uv run ruff check . && uv run mypy app
```

### Full stack (web app + API + PostgreSQL + Qdrant)

```bash
bash backend/scripts/dev_bootstrap.sh     # dev-only random secrets + TLS certs (gitignored)
docker compose -f infrastructure/docker-compose.yml up -d --build --wait
curl http://127.0.0.1:8000/api/v1/health/ready
cd backend && uv run pytest -m integration
```

The web app is at `http://localhost:3200` (use `localhost`, not `127.0.0.1`: the API accepts only this origin). The API is bound to `127.0.0.1:8000`. Postgres and Qdrant publish no host ports and sit on an internal network with no internet egress.

This is enough for signing in and uploading. **To process documents**, the workers must run too. Do the one-time steps in [docs/indexing.md](docs/indexing.md#setting-it-up), then:

```bash
docker compose -f infrastructure/docker-compose.yml --profile processing --profile indexing up -d --build --wait
```

### Database migrations & integration tests
```bash
# apply migrations (only the one-shot `migrate` service gets the migrator credential)
docker compose -f infrastructure/docker-compose.yml run --rm migrate

# databases created before migration 0005 (first script) or 0006 (second script) only: create
# the service roles once, before migrating
docker compose -f infrastructure/docker-compose.yml exec -u postgres postgres \
  sh /docker-entrypoint-initdb.d/20-processing-roles.sh
docker compose -f infrastructure/docker-compose.yml exec -u postgres postgres \
  sh /docker-entrypoint-initdb.d/30-indexer-role.sh

# integration suite: needs the test overlay (publishes Postgres on 127.0.0.1:55432)
docker compose -f infrastructure/docker-compose.yml -f infrastructure/docker-compose.test.yml up -d --build --wait
# to migrate while it is up, use the same two files, or Postgres loses that port:
#   docker compose -f infrastructure/docker-compose.yml -f infrastructure/docker-compose.test.yml run --rm migrate
bash backend/scripts/run_integration_tests.sh

# isolation of every document service, Qdrant credentials and Postgres log hygiene: attacks the real containers
# in their own compose project (needs internet)
bash backend/scripts/run_sandbox_tests.sh
```

### Qdrant credentials

| Secret file | Purpose | Who gets it |
|---|---|---|
| `patramiq_qdrant_api_key` | Full admin | Qdrant itself and one-shot operations commands |
| `patramiq_qdrant_jwt_secret` | Signs scoped tokens | Qdrant itself and whoever mints tokens |
| `patramiq_qdrant_api_token` | Read-only, one collection, 90 days | The API (mounted as `patramiq_qdrant_api_key`) |
| `patramiq_qdrant_indexer_token` | Read-write points, one collection, 90 days | The indexer (mounted as `patramiq_qdrant_api_key`) |

**Existing checkouts:** run `bash backend/scripts/dev_bootstrap.sh` once before the next `up`. It adds the missing files and keeps your other secrets.

**Renewal:** `dev_bootstrap.sh` renews the token in its last 7 days. Restart the `api` and `indexer` containers afterwards; an expired token makes `/health/ready` report Qdrant as unavailable. For other environments, use `python3 backend/scripts/mint_qdrant_token.py --help`. Replacing the JWT secret invalidates every token at once.

## Documents (Phase 3)
PDF upload and management. The API rules are in [docs/auth-contract.md §4](docs/auth-contract.md); also see [docs/document-lifecycle.md](docs/document-lifecycle.md) and [docs/storage-security.md](docs/storage-security.md).

```bash
curl -X POST "http://localhost:8000/api/v1/documents/upload?workspace_id=$WS" \
  -H "Host: localhost" -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/pdf" -H "X-PatramIQ-Filename: report.pdf" \
  --data-binary @report.pdf
```

Uploaded files go to the `doc_storage` Docker volume (never served). To reconcile storage with the database and apply retention (dry run first), run `docker compose -f infrastructure/docker-compose.yml run --rm reconcile [--apply]`.

## Processing (Phase 4)
Extracts the text and tables of an uploaded document, page by page. See [docs/processing.md](docs/processing.md).

```bash
docker compose -f infrastructure/docker-compose.yml --profile processing up -d --build
curl -X POST http://localhost:8000/api/v1/documents/$DOC/process -H "Authorization: Bearer $TOKEN"
```

**By default the worker uses a fixture provider: its text is made up, not read from your document.** For real text and answers, start the [Patram overlay](docs/processing.md#patram).

## Indexing (Phase 5)
Cuts extracted text into chunks and stores their vectors in Qdrant. It starts by itself after an extraction. Setup and operations: [docs/indexing.md](docs/indexing.md). Measuring quality: [docs/evaluation.md](docs/evaluation.md).

```bash
docker compose -f infrastructure/docker-compose.yml --profile processing --profile indexing up -d --build
curl http://localhost:8000/api/v1/documents/$DOC/index -H "Authorization: Bearer $TOKEN"
```

## Questions (Phase 6)
Answers a question from the documents of a workspace, with page citations, or says that they do not contain the answer. **It needs an Anthropic API key, costs money, and sends excerpts to Anthropic: use only public or made-up documents for now.** Setup and rules: [docs/rag.md](docs/rag.md).

```bash
curl -X POST http://localhost:8000/api/v1/chat/ask -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" -d "{\"workspace_id\": \"$WS\", \"question\": \"...\"}"
```

## Frontend
React app in `frontend/`. Design, rules and milestones: [docs/frontend.md](docs/frontend.md). Needs Node 22.22 or newer.

```bash
cd frontend
npm ci
npm run dev        # http://localhost:3200, use localhost and not 127.0.0.1
npm run check      # lint, types, tests, production build
npm run e2e        # browser tests; once before: npx playwright install chromium webkit
```

Without an Anthropic key, questions end with "Could not answer right now". To try the Ask page for free with a fake model, see [Questions](docs/frontend.md#questions).

## Authentication contract
Frontend and client rules (token storage, CSRF headers, single-flight refresh, error codes, throttles, native clients): see [docs/auth-contract.md](docs/auth-contract.md).

## Configuration

All settings use the `PATRAMIQ_` environment-variable prefix; see [backend/.env.example](backend/.env.example). Secrets are read from files under `/run/secrets/` named after the variable in lower case, for example `patramiq_db_password`. Never commit `.env` files or secrets.

In `staging` and `prod`, the service refuses to start with insecure settings. That includes TLS verification disabled, a missing Qdrant credential or one with more than read access to named collections, wildcard CORS or hosts, API docs exposed, or a superuser database role.

## Dependencies

`backend/pyproject.toml` and `backend/uv.lock` are the source of truth. `backend/requirements.txt` is exported with hashes for the Docker build. After changing dependencies, regenerate it:

```bash
cd backend && uv lock && uv export --format requirements-txt --no-dev --no-emit-project -o requirements.txt
uv export --format requirements-txt --only-group embedder --no-emit-project -o requirements-embedder.txt
```

CI fails if either file and `uv.lock` disagree.
# KhojAI
