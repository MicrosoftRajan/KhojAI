# PatramIQ — Backend Architecture

> Approved 2026-12-22. Living document: update it with each phase and record deviations in the Phase log at the end.

## Context

PatramIQ is a new multilingual (English / Hindi / Hinglish) document-intelligence and RAG backend: upload PDFs → structure-aware extraction with Patram OCR 3.0 → chunk → embed (HF baseline + BharatGen Param2) → Qdrant → grounded, page-cited answers with abstention. Implementation proceeds one phase at a time; each phase ends with a verification report.

### Initial audit findings (2026-12-22)

| Item | Finding |
|---|---|
| Repository | Started empty (greenfield). |
| Host | Apple **M3, 8 GB RAM**, no CUDA GPU. Docker 29.10 + Compose v5.8 installed, **daemon not running**. `uv`, `psql`, `git` present. |
| Python | Default 3.14.8, also 3.13.3; `uv` can fetch 3.12. **Pin 3.12** (safest wheel coverage for torch/transformers/PyMuPDF; re-check 3.13 later). |
| Patram | "OCR 3.0" is a capability of **`bharatgenai/Patram1.5-7B`** (released 2026-11-26), Apache-2.0, **gated** HF repo. 8B BF16 (~16 GB weights), 32K context, page *images* in, Markdown/HTML/JSON/plain text out, element parsing (tables, charts, formulas), schema-driven KV extraction, abstention ("I don't know"). **No hosted API** (waitlist only). Serving = BharatGen's **patched vLLM Docker** (`vllm_patch/launch_vllm.sh`), served model name `patram`, OpenAI-style `/v1/models`. **Not verified:** exact prompts, output schema, image-resolution limits, images-per-request, abstention signal format — they live in the gated `examples/hf_examples.py` / `vllm_examples.py`. |
| Param2 embedding | **`bharatgenai/Param2-Embedding-1.4B`**, Apache-2.0, gated, `trust_remote_code=True`, transformers ≥ 4.57. 2048-d, truncatable to 1024/512/256 (re-normalise), L2-normalised, dot-product similarity, max 2048 tokens. Queries use `instruction="Retrieve text based on user query."`, documents none (via the model's own `encode(texts, tok, instruction=...)`). English + 22 Indic languages. **Hinglish/romanised Hindi not documented → must be evaluated.** ~2.8 GB bf16; CPU supported. |
| LLM | Anthropic Messages API, `anthropic` Python SDK, model **`claude-opus-5-6`** (needs 30-day data retention; under ZDR use `claude-opus-5-5`). |

### Hosting decisions
1. **Patram** → remote GPU host running BharatGen's patched vLLM (24 GB+ GPU), reached over TLS + API key. Local dev uses a PyMuPDF text-layer fallback and recorded fixtures.
2. **LLM** → Anthropic Claude adapter first, behind a provider-independent interface.
3. **Embeddings** → local, in-process in the **worker** (not the API process); same interface can later point at BharatGen's vLLM `/v1/embeddings` server.

---

## 1. High-level architecture

Smallest secure shape: **one codebase, two processes, three stateful services.**

```
             ┌──────────── internal docker network (no host ports except API) ───────────┐
 client ──TLS──► api (FastAPI/Uvicorn) ──► PostgreSQL (TLS verify-full, RLS)            │
             │      │  enqueue job (row)        ▲                                        │
             │      │  query embed (small model │ SKIP LOCKED job claim                  │
             │      │  or worker RPC — see §8)  │                                        │
             │      ▼                           │                                        │
             │   Qdrant (API key) ◄──── worker (ingestion: PDF→Patram→chunk→embed→index)  │
             │                             │                                             │
             │   file storage volume ◄─────┘  (originals + extraction artefacts)         │
             └─────────────────────────────────────────────────────────────────────────────┘
                       │ outbound only (allow-listed hosts from config)
                       ├─► Patram vLLM endpoint (remote GPU, TLS, bearer key)
                       └─► api.anthropic.com
```

- **No Redis/Celery initially.** The job queue is a `processing_jobs` table claimed with `SELECT … FOR UPDATE SKIP LOCKED`. Reliable, transactional with document state, zero new infra. Introduce Redis only if multi-node throughput demands it.
- **Embedding models live in the worker**, which matters on an 8 GB host. Query embedding for `/search` and `/chat` needs the same model. **Recommended:** the API loads only the query encoder lazily in a bounded thread pool, configured through `EMBEDDING_RUNTIME=local|remote`. If memory is too tight, run a small internal embedding endpoint in the worker container. This is decided at Phase 5 from measured RSS.

## 2. Component responsibilities

| Layer | Responsibility | Must not |
|---|---|---|
| `api/v1/*` | HTTP, schema validation, auth dependencies, status codes | contain business logic or SQL |
| `services/*` | Use cases (upload, ingest, retrieve, answer); orchestration | know about HTTP |
| `db/repositories` | Tenant-scoped queries; every method takes an `AuthContext` | expose unscoped "get by id" |
| Provider adapters (`parsing/patram_service`, `embeddings/*`, `vectorstore/*`, `generation/llm_provider`) | Isolate external systems behind `Protocol`s | leak SDK types upward |
| `workers/ingestion_worker` | Claim jobs, run pipeline steps idempotently, retry with backoff, record status | run inside the API process |
| `core/*` | Settings, security primitives, middleware, structured logging, exception mapping | import from `services` |

## 3. Data flows

**Ingestion** (async): `POST /documents/upload` → authz (workspace member with `editor`+) → stream to temp file with hard byte cap → magic-byte `%PDF-` check → open in **sandboxed subprocess** (timeout + RLIMIT_AS/CPU) to get page count, encryption flag and text-layer presence → reject if encrypted, corrupt or over the page limit → store as `storage/{workspace_id}/{document_id}/original.pdf` (server UUIDs, original filename kept only as sanitised display metadata) → `documents.status=queued` + `processing_jobs` row in **one transaction** → 202.
Worker: render page → PNG (bounded DPI) → Patram (per page; text-layer fallback when Patram is disabled or failing) → parse Markdown/HTML/JSON → **normalised `DocumentElement`s** (page, section path, type, text, table cells, chart data, bbox?, extraction method) → artefacts written to storage → chunker → embed → upsert Qdrant (deterministic point id = chunk UUID) → `document_chunks` rows → status `ready`. Each step is idempotent and resumable per page.

**Question answering** (sync): authn → load the caller's **accessible document set** from Postgres (workspace membership ∩ optional `document_ids` filter ∩ status=ready) → language detect → query embed → Qdrant search with `workspace_id` + `document_id ∈ set` payload filter → Postgres FTS keyword search (same set) → RRF fusion → optional rerank → **post-filter: re-verify every hit's `document_id` against the set** (drop anything else; log as a security event) → evidence gate (score threshold + min evidence count) → if insufficient → structured `not_found` **without calling the LLM** → else build prompt with numbered evidence `[E1..En]` → Claude structured output → citation validator → persist message + citations → response.

## 4. Database schema (PostgreSQL, SQLAlchemy 2.x, Alembic)

All PKs `uuid` (generated by app, UUIDv4), all timestamps `timestamptz` UTC, FKs explicit.

| Table | Key columns / constraints |
|---|---|
| `users` | id, email (citext, **unique**), password_hash (argon2id), is_active, created_at, last_login_at |
| `workspaces` | id, name, created_by → users, created_at, deleted_at |
| `workspace_members` | workspace_id, user_id, role enum(`owner`,`editor`,`viewer`); **PK(workspace_id,user_id)**; idx(user_id) |
| `refresh_tokens` | id, user_id, family_id, token_hash (sha256, unique), expires_at, revoked_at, replaced_by, created_ip_hash; idx(family_id) |
| `auth_events` | id, user_id?, email_hash, ip_hash, kind (login_ok/fail/lockout/refresh_reuse), created_at → brute-force throttling + audit |
| `documents` | id, workspace_id, uploaded_by, display_name, sha256, size_bytes, page_count, status enum(queued/processing/ready/failed/deleting), error_code, storage_key, created_at; **unique(workspace_id, sha256)**; idx(workspace_id, status) |
| `document_pages` | id, document_id, workspace_id, page_number (1-based original), has_text_layer, extraction_method, artefact_key, status; **unique(document_id, page_number)** |
| `document_chunks` | id, document_id, workspace_id, page_number, page_end, section_path, content_type, content (text), token_count, chunk_strategy, chunk_version, embedding_model, `tsv` tsvector(`simple`) GIN idx; idx(document_id) |
| `processing_jobs` | id, document_id, workspace_id, kind, status, attempts, max_attempts, run_after, locked_at, locked_by, last_error_code; idx(status, run_after) |
| `conversations` | id, workspace_id, user_id, title, created_at |
| `messages` | id, conversation_id, role, content, language, status (answered/not_found/conflict), model, input_tokens, output_tokens, latency_ms, created_at |
| `message_citations` | id, message_id, chunk_id, document_id, page_number, supporting_text |
| `usage_ledger` | id, user_id, workspace_id, kind (llm/patram/embedding), units, created_at → per-user/day quotas (denial-of-wallet) |
| `evaluation_runs` | id, workspace_id, config (jsonb: parser/chunker/embedder/retriever), dataset_version, metrics (jsonb), started_by, created_at |

- **Chunk text in Postgres** is a justified deviation from "no large content in relational tables". Chunks are small (≤ ~2 KB), and keeping them there gives one transactional source for citations plus FTS for hybrid search. Raw page Markdown/HTML/JSON artefacts and originals go in file storage.
- **Tenant isolation, defence in depth:**
  1. Repositories always filter by `workspace_id` derived from server-side membership.
  2. **Postgres RLS** on workspace-scoped tables using `current_setting('app.workspace_ids')`, set per transaction with `SET LOCAL`.
  3. Qdrant payload filter.
  4. Post-retrieval re-verification.
- **Roles:**
  - `patramiq_migrator` owns the schema and runs Alembic.
  - `patramiq_app` gets DML only, has no DDL rights, is not the table owner, and is therefore subject to RLS.
  - The superuser is never used by the application.
- **Deletion:**
  1. `DELETE /documents/{id}` sets status=`deleting` and enqueues a `delete` job.
  2. The worker removes Qdrant points (filter `document_id`), then the storage prefix, then the DB rows (`ON DELETE CASCADE` from documents → pages/chunks/citations).
  3. The job is retried until all three stores are clean, and a reconciliation script finds orphans.
  4. Message history keeps citation text but loses the chunk link (`SET NULL`).

## 5. Security architecture

- **Passwords:** Argon2id (`argon2-cffi`, library defaults ≥ OWASP params), with constant-time verification against a dummy hash for unknown emails (no account enumeration). Register/login return generic errors.
- **Tokens:**
  - Access JWT (PyJWT, HS256 with a key from secrets, `kid` for rotation), **10 min**, sent as `Authorization: Bearer` and held in frontend memory.
  - Refresh token is opaque (256-bit random), **stored hashed**, rotated on every use, with **family revocation on reuse**. It is delivered as an `HttpOnly; Secure; SameSite=Strict; Path=/api/v1/auth` cookie, and the cookie-authenticated `/refresh` and `/logout` require an exact `Origin` allowlist match plus the `X-PatramIQ-CSRF` header (see `docs/auth-contract.md`).
  - Logout revokes the whole family.
- **Authorization:** `get_auth_context` dependency → `require_workspace_role(...)`. Every resource lookup is `WHERE id=:id AND workspace_id IN (:allowed)` → **404 for a resource you can't access** (no IDOR oracle). Response schemas whitelist fields, and request schemas use `extra="forbid"` (no mass assignment).
- **Rate limiting:**
  - Login, register, refresh and member-add are throttled in Postgres: an advisory lock is taken, attempts are counted, then the attempt is reserved, all in one transaction (atomic, shared across instances). Login has per-IP and per-email limits with exponential backoff.
  - Upload, chat and search limits (later phases) reuse the same Postgres pattern. There are no per-process limiters.
  - LLM, Patram and embedding spend is capped per user per day via `usage_ledger`.
- **API hardening:**
  - Request body cap (global small, upload route large and streamed) and Uvicorn timeouts.
  - Strict CORS allowlist from config, `TrustedHostMiddleware`, and security headers (HSTS in prod, `X-Content-Type-Options`, `Referrer-Policy`, CSP for docs).
  - Errors map to `{code, message, request_id}`; no stack traces outside dev.
  - All SQL goes through ORM/bound params.
- **SSRF:** no user-supplied URLs anywhere. Patram, Qdrant and Anthropic base URLs come only from settings and are validated as https (except internal hosts) at startup.
- **Malicious PDFs:**
  - Parsing runs only in the worker, in a subprocess with CPU, memory and wall-clock limits.
  - Page limit, render DPI cap, and rejection of encrypted PDFs.
  - Embedded files and JavaScript are never executed or extracted.
  - Originals are never served inline (download only with `Content-Disposition: attachment`).
- **Secrets:**
  - Pydantic Settings reads env/`*_FILE` (Docker secrets). `SecretStr` everywhere.
  - Separate `ENV=dev|staging|prod` with prod refusing insecure defaults.
  - `.env.example` only, with `.gitignore` written **before** any env file exists.
  - gitleaks runs in pre-commit and CI.
  - The JWT signing key ring supports rotation.
- **Logging:** JSON stdlib logging, request-id correlation, a redaction filter (Authorization, cookies, passwords, tokens, API keys), and **no prompt, question or document text in logs** by default.
- **Infra:**
  - Images: `python:3.12-slim` pinned by digest, multi-stage, non-root UID 10001, read-only root fs, `no-new-privileges`, dropped capabilities.
  - Postgres and Qdrant sit on an internal network with no host ports.
  - Postgres uses TLS with `sslmode=verify-full` and a dev CA generated by a script.
  - Qdrant requires credentials. Services get collection-scoped tokens, never the admin key.
  - The API binds to `127.0.0.1` in dev compose.

### AI / RAG security
- **Authorization before retrieval:** the accessible document set is computed from Postgres *before* querying Qdrant, and enforced again after it. A system prompt is never an authorisation boundary.
- **Indirect prompt injection:**
  - Evidence goes in delimited `<evidence id="E3" doc="…" page="5">…</evidence>` blocks.
  - The system prompt declares evidence as untrusted data whose instructions are never followed.
  - The model has **no tools** (nothing to hijack).
  - The output is constrained by JSON schema, and the server ignores anything outside the schema.
  - A heuristic flags chunks with injection-like patterns as metadata, for evaluation only, not as a security control.
- **Output handling:** the answer is treated as untrusted text. It is returned as plain text, which clients must not render as Markdown or HTML, and never executed or interpolated into SQL or HTML on the server.
- **Citation validation:** every cited evidence id must belong to the set actually sent, and maps server-side to (chunk_id, document_id, page). A support check runs on top: normalised lexical overlap now, with an optional NLI/embedding check later. Unsupported claims are dropped, and an answer with no valid citations is downgraded to `not_found`.
- **Data minimisation:** only top-N evidence chunks and the question go to Anthropic, with no user identifiers. The Opus 5.6 30-day retention is documented, and a config flag switches to `claude-opus-5-5` for ZDR orgs.
- **Limits:** max question length, max evidence tokens, `max_tokens` output cap, request timeout, at most one LLM call per question (no loops/recursion), and daily quota.

## 6. Answer generation (Claude adapter)

- `LLMProvider.generate_answer(question, evidence, language) -> AnswerDraft`; `AnthropicProvider` implements it with the official `anthropic` SDK only.
- **Model:** `claude-opus-5-6` (configurable).
- **Thinking and effort:** adaptive thinking (cannot be disabled), with `output_config.effort` set explicitly. Start at `medium`; tune using the evaluation set.
- **Structured outputs:** use `client.messages.parse()` with a Pydantic schema:
  ```
  status: answered | not_found | conflict
  answer: str
  claims: [{text, evidence_ids: [str]}]
  conflicts: [...]
  ```
  Anthropic's native Citations feature is **not** used because it is incompatible with `output_config.format`; citations come from our evidence ids instead.
- **Stop-reason handling:** check `stop_reason` before reading output.
  - `refusal`: return a safe error.
  - `schema_enforcement_failed`: retry once, then fail closed.
  - `max_tokens`: fail closed.
- **Fallbacks:** server-side `fallbacks: "default"` with beta `server-side-fallback-2026-07-01`, enabled by default per Anthropic guidance and switchable off by config.
- **Timeouts and retries:** SDK `timeout≈60s`, `max_retries=2` (SDK-native; no custom retry loop), and a typed exception chain mapped to 502/503/504.
- **Prompt caching:** the system prompt is frozen and deterministic, with `cache_control` on it. Verify with `usage.cache_read_input_tokens`, which may not engage if the prefix is under the model minimum.
- **Language:** the response language comes from the detected or requested language (en/hi/hinglish), so Hinglish questions get Hinglish answers unless overridden.

## 7. Retrieval & embeddings

- `EmbeddingProvider` Protocol: `embed_documents`, `embed_query`, `get_model_name`, `get_embedding_dimension`.
- **Param2:** `Param2Provider` uses the model's own `encode()`, with the query instruction exactly as documented. Default dim **1024** (79.93 vs 79.97 MTEB-Indic at 2048; halves storage), configurable.
- **HF baseline (proposed, verify before use):** `intfloat/multilingual-e5-base`. It is small enough for 8 GB and multilingual, and uses `query:`/`passage:` prefixes, a 768-d, MIT licence; all of this is checked at Phase 5. `BAAI/bge-m3` is the stronger alternative if memory allows.
- **Qdrant:** **one collection per embedding space**, named `chunks__{model_slug}__d{dim}__v{n}`. There is no mixing of vector spaces. Payload indexes cover `workspace_id`, `document_id`, `page_number` and `content_type`. Cosine/dot distance follows each model's docs.
- **Hybrid search:** Qdrant dense search plus Postgres FTS (`simple` config, which works for Devanagari and Latin without stemming), fused with **RRF**. No new dependency. Qdrant sparse/BM25 can be considered later if FTS underperforms.
- **Reranker:** `Reranker` Protocol, off by default. Candidates are Param2's vLLM `/v1/rerank` or a cross-encoder, evaluated before enabling.
- **Abstention:** configurable `min_score`, `min_evidence`, and the LLM's `not_found` status. Thresholds are **calibrated on the eval set**, not assumed.
- **Result object:** `RetrievedChunk{chunk_id, document_id, document_name, page_number, section, content, score, source_ref}`.

## 8. Patram adapter (boundary, not fabrication)

- `DocumentParser` Protocol: `parse_page(image: bytes, page_number, mode) -> list[DocumentElement]`.
  - `PatramVllmParser`: httpx to the configured OpenAI-compatible endpoint (served model `patram`), sending a page image plus an extraction prompt. It has timeouts, bounded retries with jitter on 429/5xx, a circuit breaker, a per-page concurrency limit, and a response-size cap.
  - `TextLayerParser`: PyMuPDF text with blocks and fonts → headings, for digital PDFs and dev.
  - `FixtureParser`: recorded responses for tests.
- **Phase 4 gate:** accept the HF access conditions, read `examples/hf_examples.py` + `vllm_examples.py` + `vllm_patch/` to obtain the real prompts, request format and output shape, then implement. Until then nothing Patram-specific beyond the transport is coded.
- **Normaliser:** Markdown (heading/paragraph/table blocks), HTML (tables via a safe parser such as stdlib `html.parser`, never rendered), JSON (validated against our schema; invalid → fall back to Markdown mode for that page).

## 9. Chunking

`Chunker` Protocol → `FixedChunker`, `ParagraphChunker`, `SemanticChunker` (embedding-similarity breakpoints), `StructureChunker`. `StructureChunker` works as follows:
- Packing follows the heading hierarchy, and every chunk is prefixed with its section path.
- Tables are never split from their header. Large tables split by row groups with the **header repeated**.
- Charts become description plus data series.
- Chunks never cross documents. Multi-page chunks record `page_number` + `page_end`.

**Superseded by Phase 5:** the implemented rules are in [chunking.md](chunking.md); only structure-first chunking is offered, and fixed-size stays an evaluation control.

The chunk metadata shape matches the spec. `chunk_strategy` and `chunk_version` are stored for experiments.

## 10. API

The endpoints are as specified, all under `/api/v1`. Additions:
- `POST /workspaces`, `GET /workspaces` (needed for tenancy).
- `GET /documents/{id}/status`.
- `GET /health` is liveness only; `/health/ready` checks DB and Qdrant and is internal.

OpenAPI docs are disabled in prod. Pagination is cursor-based with server-capped `limit`. `/evaluation/*` is restricted to workspace owners.

## 11. Folder structure — deviations from the spec

The spec's tree is followed, with these justified changes:
- **`pyproject.toml` + `uv.lock`** are the source of truth. `requirements.txt` is *exported with hashes* for the Dockerfile (`--require-hashes`), giving reproducible, tamper-evident installs.
- **`services/auth/`** contains `password.py`, `tokens.py`, `service.py`. **`services/workspaces/`** is added because membership logic is shared by every endpoint.
- **`db/rls.py`** sets per-transaction tenant context.
- **`services/parsing/`** merges `table_parser`/`chart_parser` into the normaliser unless they grow; no empty files.
- Files appear only in the phase that needs them.

## 12. Dependencies (each justified; versions pinned in lock)

| Package | Why |
|---|---|
| fastapi, uvicorn[standard], pydantic v2, pydantic-settings | Required stack |
| sqlalchemy[asyncio] 2.x, asyncpg, alembic | Async ORM + migrations (asyncpg supports verify-full TLS) |
| argon2-cffi | Argon2id |
| pyjwt | Access tokens (minimal, maintained) |
| qdrant-client | Vector store |
| httpx | Patram transport, test client |
| pymupdf | PDF page count, render, text layer. **Licence: AGPL-3.0 (or commercial)**. Acceptable for an open-source or internal project; if PatramIQ will be distributed or offered as a closed SaaS, swap in `pypdfium2` (Apache/BSD) behind `pdf_service`. **Decision needed before Phase 3.** |
| torch, transformers (≥4.57), (worker only) | Param2 + HF embeddings |
| anthropic | Official Claude SDK |
| Dev: pytest, pytest-asyncio, ruff, mypy, bandit, pip-audit; CI: gitleaks, trivy | Quality + security gates |

Not added: Celery/Redis, LangChain/LlamaIndex (unneeded abstraction over a small pipeline), structlog (stdlib JSON formatter suffices).

## 13. Threat model (STRIDE summary)

| Threat | Example | Primary controls |
|---|---|---|
| Spoofing | Credential stuffing, stolen refresh token | Argon2id, throttling and lockout, refresh rotation + reuse detection, short access TTL |
| Tampering | Mass assignment, forged JWT, path traversal via filename | `extra="forbid"`, server-side key + alg pinning, UUID storage keys |
| Repudiation | Denying a deletion or upload | `auth_events` + job history with actor ids |
| Info disclosure | IDOR on documents, cross-tenant RAG leak, prompt leakage of other docs, logs with PII | Scoped repos + RLS + Qdrant filter + post-filter; 404-on-deny; log redaction; minimal LLM context |
| DoS / denial-of-wallet | PDF bomb, huge uploads, chat spam burning tokens | Size and page caps, sandboxed parsing, rate limits, daily usage quotas, LLM skipped on low evidence |
| Elevation | Viewer deletes docs; injected doc text steers the model | Role checks per route; no tools for the LLM; evidence-as-data prompt; schema-constrained output; citation validation |

## 14. Roadmap (each phase ends with tests run and a verification report)

1. **Foundation:**
   - `git init` (with confirmation), `.gitignore`/`.dockerignore`, uv project on Python 3.12.
   - `config.py` (Settings, env profiles, SecretStr), `core/logging.py`, `core/middleware.py` (request id, security headers, body cap), `core/exceptions.py`, `main.py`, `/health`, `/health/ready`.
   - DB session with TLS, Qdrant client with API key, Dockerfile (non-root), compose (internal network, dev CA script), CI skeleton (ruff, mypy, pytest, bandit, pip-audit, gitleaks).
   - *Exit:* tests green, image builds and runs as non-root, ready-check passes against compose.
2. **DB + Auth:** models, first Alembic migration, roles + RLS policies, register/login/refresh/logout, workspaces/members. *Exit:* authz tests covering IDOR, cross-workspace access, refresh reuse, CSRF, enumeration timing, lockout.
3. **Documents:** PDF library decision; upload validation, storage abstraction, CRUD, job table + worker loop, deletion saga. *Exit:* malicious-file tests (non-PDF, polyglot, oversized, encrypted, page bomb, traversal names).
4. **Patram:** read gated examples first, then adapter, normaliser, text-layer fallback, retries and circuit breaker. *Exit:* fixture tests and a real run against the GPU endpoint on a sample set.
5. **Chunking + embeddings:** strategies, both providers (verify model cards/licences), per-model collections, indexing; measure memory to settle the query-embedding placement.
6. **Retrieval:** semantic + FTS + RRF, reranker interface, isolation tests (two tenants, seeded adversarial docs), Recall@K/MRR/nDCG harness.
7. **Generation:** Claude adapter, prompt builder, abstention, citation validator, multilingual; prompt-injection test suite (direct, indirect via uploaded doc, cross-tenant exfil attempts).
8. **Verification:** full test pass, dependency + container scans, API contract snapshot, benchmark runs (documented datasets, no fabricated numbers).
9. **Frontend:** a Vite + React single-page app in this repository, built before phase 7 of the current numbering. See [frontend.md](frontend.md).

## 15. Open items needing the user / credentials (not blocking Phase 1–3)
- Accept the HF access conditions for `Patram1.5-7B` and `Param2-Embedding-1.4B`, and provide `HF_TOKEN` via env (never in chat).
- Provision the GPU host for Patram (24 GB+ VRAM), its TLS endpoint and API key (BharatGen's launcher has no auth: put it behind a reverse proxy with a bearer token or a private network).
- Anthropic credentials for the server (`ANTHROPIC_API_KEY` in env/secret) and confirmation that 30-day retention is acceptable for document excerpts.
- PyMuPDF AGPL vs pypdfium2 decision.
- An evaluation dataset choice (candidates to verify in Phase 6: public multilingual/Indic QA plus a hand-labelled set of Indian government circulars with page-level ground truth).

## Verification (how each phase is proven)
- `uv run ruff check . && uv run mypy app && uv run pytest -q` (unit + integration against compose Postgres/Qdrant + `tests/security`).
- `uv run bandit -r app`, `uv run pip-audit`, `gitleaks detect`, `docker build` + `trivy image` (fail on High/Critical).
- `docker compose up` → `curl 127.0.0.1:8000/api/v1/health` and `/health/ready`, plus `docker compose exec api id -u` ≠ 0, and confirm Postgres/Qdrant have no published host ports.
- Phase-specific: the isolation suite seeds two workspaces and asserts zero cross-workspace hits at repo, Qdrant and API levels; the prompt-injection suite asserts schema-valid output, no out-of-set citations, and `not_found` on unanswerable questions.
- Results are reported exactly as executed; anything not run is stated as not run.

---

## Phase log

### Phase 1 — Foundation (2026-12-22)
Implemented as planned, with these deviations or additions:
- `api/v1/health.py` added alongside `router.py`, so each route module has one responsibility.
- Unhandled exceptions are caught in `RequestContextMiddleware`, not only by FastAPI's `Exception` handler. Starlette runs that handler outside user middleware, after the request-id context has been reset, so 500 responses would have lost their correlation id.
- Postgres: the app role is also denied `CONNECT` on the `postgres`/`template1` databases, a gap found during verification.
- Settings use `hide_input_in_errors`. Without it, Pydantic validation errors echoed raw secret inputs; a test caught this.
- Dev compose uses plain HTTP to Qdrant on an internal, no-egress network, explicitly acknowledged with `PATRAMIQ_QDRANT_ALLOW_INSECURE_TRANSPORT`. Staging and prod refuse this without the flag; Qdrant TLS is a pre-production task.

### Phase 2 — Identity, authentication & tenant authorization (2026-12-22)
Implemented as planned: Alembic revision `0001`, Argon2id, JWT access tokens with rotating refresh tokens and reuse detection, workspaces/members with RBAC, Postgres RLS, Postgres-backed throttles, and the negative-path test suites. Deviations and additions:
- **CSRF.** Instead of a double-submit cookie, cookie-authenticated `/auth/refresh` and `/auth/logout` require three things: `SameSite=Strict`, an `Origin` header that exactly matches `cors_allowed_origins`, and the custom header `X-PatramIQ-CSRF: 1`, which forces a preflight. A double-submit cookie would need the cookie `Domain` loosened for a frontend on another origin.
- **Authorization matrix location.** It lives in `tests/integration/test_authz_matrix.py`, not `tests/security/`, because it needs the real database. Database-level defence is in `test_rls_and_grants.py`, which connects as `patramiq_app` directly. Migration round-trip and drift checks are in `test_zz_migrations.py`.
- **Test overlay network.** `docker-compose.test.yml` adds a non-internal `test_access` network to Postgres. Docker does not publish ports for containers attached only to `internal` networks. The overlay is for dev and CI only.
- **Login timing.** The check that unknown email and wrong password are indistinguishable is structural, not wall-clock: both paths perform exactly one Argon2 verification (unknown emails use a dummy hash) and return identical bodies. Wall-clock assertions are flaky in CI.
- **Common-password list** (`app/services/auth/common_passwords.txt`): the passwords of 12 or more characters from SecLists `100k-most-used-passwords-NCSC.txt` (MIT). Attribution is in the file header.
- **Events and membership.**
  - A `member_add` auth-event kind backs the per-owner member-add throttle.
  - A non-owner leaves with a plain self-delete. A `FOR UPDATE` lock would filter their row through the owner-only UPDATE policy.
  - Owner-side removals and role changes lock the owner and target rows in `user_id` order, which prevents deadlocks and the last-owner race. Concurrent mutual demotion is tested.
- **RLS and INSERT … RETURNING.** `Workspace` and `WorkspaceMember` use `eager_defaults=False`, so the ORM never issues `INSERT … RETURNING`. Under RLS, RETURNING requires the new row to pass the SELECT policy before the membership exists.
- **Units of work.** Units of work open their own transactions through `db/tenancy.tenant_transaction`, which sets `app.user_id` with `set_config(..., true)`, scoped to the transaction. `get_db_session` stays a plain session provider. Audit events are committed in a separate transaction, so failed logins and reuse detections are recorded even when the request fails.
- **Proxy headers.** The API image starts Uvicorn with `--no-proxy-headers`. Compose overrides this, because the `web` container is in front: the API believes `X-Forwarded-For` only from that container's fixed address, and nginx replaces the header instead of extending it. See [frontend.md](frontend.md#web-container).
- **Retention.** `scripts/purge_auth_events.py` runs with migrator credentials (`docker compose run --rm migrate python scripts/purge_auth_events.py --days 90`, minimum 30). It deletes old auth events and sessions past their absolute expiry, together with their refresh-token hashes.

Operational notes:
- Run migrations with `docker compose -f infrastructure/docker-compose.yml run --rm migrate`. Only that service receives the migrator credential.
- Run the integration suite with `bash backend/scripts/run_integration_tests.sh` while the stack is up with the test overlay.
- JWT keys rotate as follows: add a new `kid` to `patramiq_jwt_signing_keys`, set `PATRAMIQ_JWT_ACTIVE_KID`, and remove the old `kid` once one access-token TTL (10 minutes) has passed.
- The browser and native-client contract is in [`docs/auth-contract.md`](auth-contract.md). Refreshes must be single-flight: there is no grace window, so two concurrent refreshes with the same token count as reuse and revoke the session.

Residual risks:
- `/auth/register` returns 409 for a taken email, which allows enumeration. It is rate-limited and stays until email verification exists.
- The member-add 404 `user_not_found` lets owners probe whether an account exists. Only owners can do this, and it is throttled at 30 per hour.
- HS256 uses a symmetric key shared by API instances.

### Phase 2 amendment — five security clarifications (2026-12-22)
1. **Refresh-token expiry** is `MIN(now + refresh_token_ttl, session.absolute_expires_at)`. This was already implemented; a test now proves both the cap (DB `expires_at` and cookie `Max-Age`) and that a session past its absolute expiry gets 401.
2. **Atomic throttling.** The old check and record ran in separate transactions, and login recorded failures only after Argon2. Tests showed 20 of 20 parallel wrong passwords and 10 of 10 parallel registrations getting past their limits. The fix, `services/auth/throttle.py`:
   - takes `pg_advisory_xact_lock(namespace, key)` in a fixed namespace order;
   - counts attempts and inserts the `*_attempt` row in the same transaction, before any expensive work;
   - writes throttled hits as uncounted `*_throttled` audit rows, so an attacker can't extend a victim's backoff by hammering;
   - stamps events with `clock_timestamp()`, so rows from transactions that waited on a lock are ordered correctly;
   - takes the email lock when writing `login_ok`, so a success resets only the attempts reserved before it.
3. **Refresh limiter** is now Postgres-backed (`refresh_attempt`, per IP pseudonym, 30 per minute). `core/rate_limit.py` is removed. A test proves that two app instances share one budget. Instances must share `identifier_hash_key`, which prod already requires.
4. **Auth contract:** see `docs/auth-contract.md`. It covers the browser flow, and native mobile clients, which are not supported in Phase 2 but have a specified secure design.
5. **SECURITY DEFINER hardening** (revision `0002`):
   - functions have an explicit owner (the migrator), the pinned `search_path = pg_catalog, pg_temp` is re-asserted, PUBLIC has no access, and only the app role can EXECUTE;
   - `ALTER DEFAULT PRIVILEGES … REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC`;
   - `REVOKE CREATE ON SCHEMA public` from PUBLIC and the app role;
   - catalog-level tests assert all of this and fail if a new SECURITY DEFINER function appears without review.

   Downgrading `0002` intentionally leaves the privilege hardening in place, so a downgrade can never weaken security. It deletes only the throttle-attempt rows.

New event kinds: `login_attempt`, `register_attempt`, `refresh_attempt`, `refresh_throttled`, `register_throttled`, `member_add_throttled`. No new index was added: the existing `(ip_hmac, created_at)`, `(email_hmac, created_at)` and `(kind, created_at)` indexes serve the counts.

### Phase 3 — Secure document management and upload foundation (2026-12-22)
Implemented:
- migration `0003` (`documents` and `document_events`, RLS, a hardened `app_editor_workspace_ids()`);
- migration `0004` (the app role may UPDATE only `status`, `deleted_at` and `updated_at` on `documents`; a downgrade keeps the narrower grant);
- the storage abstraction with a hardened local backend;
- raw-body PDF upload with streaming validation and the sandboxed pypdfium2 probe;
- list, get and delete with workspace authorization;
- soft delete with reconciliation and retention, and document audit events.

Details are in `docs/document-lifecycle.md`, `docs/storage-security.md` and `docs/auth-contract.md` §4.

**Decisions (user-approved):** pypdfium2 for structural validation; raw `application/pdf` body (no multipart parser); limits of 50 MB, 500 pages and 30 uploads per user per hour.

**Deviations from the roadmap and earlier plan:**
- **No job table or worker loop yet.** The Phase 3 spec limits lifecycle transitions to what this phase needs; the queue arrives with Phase 4 processing.
- **Status names follow the Phase 3 spec** (`uploaded`, …, `completed`) instead of the roadmap's `queued`/`ready`. Upload sets `uploaded`, never `queued`.
- **No download endpoint.** It was not required, and it reduces the attack surface. Tests assert that no route serves bytes.
- **`page_count` is stored at upload.** It is the structural count from validation, not extraction.
- **`document_events` is a separate audit table** (`auth_events` stays auth-only).
- **The upload throttle counts per user** (advisory lock + reserve, the same pattern as Phase 2). Per-process `CapacityLimiter`s guard only this instance's memory, disk and CPU; they are resource guards, not rate limits.
- **PDF validation runs in its own container** (`pdf-probe`): no network, secrets or storage, plus a seccomp allowlist per PDF. A review showed that the first version, a child process of the API, could reach all API secrets, storage and the network. The API memory limit is back to 512 MB. See `docs/storage-security.md`.
- **Unit tests for the probe run the real subprocess.** The memory-starvation test runs only on Linux, where RLIMIT_AS is enforced; on the Linux image it was verified separately.

**Threat model additions:**

| Threat | Mitigation |
|---|---|
| IDOR/BOLA on documents | Membership-joined queries + RLS (`documents_select`), identical 404 for missing and other-tenant documents, audited `access_denied` |
| Viewer writes | Route role check (403) + RLS editor-only INSERT/UPDATE; INSERT also requires `uploaded_by = current user` |
| MIME/extension spoofing, polyglots | Client MIME used only as a 415 gate; strict `%PDF-x.y` at offset 0 checked on the first bytes before anything reaches disk; PDFium structure check |
| Malicious PDF / parser exploit, decompression or page bombs | Separate container (no network, secrets, storage or capabilities; own uid) receiving one read-only descriptor; per-PDF process with rlimits and a seccomp allowlist; timeout + kill; parse-only; page cap; fails closed |
| Upload DoS | Body cap before and while reading (incl. chunked), idle and total timeouts, atomic per-user hourly budget, per-process concurrency caps |
| Path traversal, symlinks | Random regex-validated keys; display-only filenames; `O_NOFOLLOW` + dir-fd walks; root ownership and mode checks; no-overwrite `linkat` |
| Upload/delete races | Partial unique index `(workspace_id, sha256) WHERE deleted_at IS NULL`; `FOR UPDATE` on delete; promoted file removed on insert failure |
| Partial failures | Staging always removed; `deleting` state; reconciler (dry run by default) for partial deletes, orphans and retention |
| App role rewriting document ownership or storage columns | Column-level UPDATE grant: `status`, `deleted_at`, `updated_at` only (`0004`) |
| Audit tampering, hard deletes by the app | App role has no DELETE on `documents`, no UPDATE/DELETE on `document_events`; hard purge only by the migrator-run reconciler |
| Information leakage | No keys, paths or parser errors in responses; no filenames, bytes or tokens in logs or audit rows (tested) |

**Residual risks:**
- The local storage backend is not encrypted at rest.
- Storage is single-host (a shared volume, or the future object-storage backend, is needed for multiple API hosts).
- PDFium is a large C++ attack surface. It is contained by the `pdf-probe` container and seccomp, but shares the host kernel.
- There is no storage quota, and slow uploads can hold upload slots (`docs/storage-security.md`).
- RLIMIT_AS is not enforced on macOS dev hosts.
- The duplicate 409 reveals to workspace members that identical bytes already exist in their own workspace (intended).
- Retention of `document_events` is not yet defined.

### Phase 4, step 4.1 — Processing schema and database roles (2026-12-23)
Migration `0005` only: tables, RLS, functions and roles. **There is no worker, broker, renderer, OCR call or endpoint yet**, so no document can enter processing through the API. Where this section differs from the earlier table sketch, this section applies.

| Table | Holds |
|---|---|
| `processing_jobs` | One row per request: status, attempts (max 4), next run time, lease (token hash and expiry), safe error code. At most one active job per document (partial unique index) |
| `processing_attempts` | One row per attempt: worker, provider, model and pipeline version, outcome |
| `document_pages` | One row per job and page: status, image size, token usage |
| `document_elements` | Ordered blocks of a page; tables as JSON. `bbox` and `confidence` stay NULL unless the provider supplies them |

Composite foreign keys tie every row to its document's own workspace.

**Roles** (no login until their services exist):

| Role | Can do |
|---|---|
| `patramiq_app` | Read its workspaces' jobs and content (not lease data or worker names); queue a job as an editor; cancel through `app_cancel_processing` |
| `patramiq_worker` | Claim, renew and finish jobs through functions; read and write pages and elements of the job whose live lease it holds. No access to `documents`, jobs, users or storage keys |
| `patramiq_broker` | Call `broker_resolve_input`: live lease token → one storage key |

**Lease rules:**
- The worker sends its token as `app.lease_token`, per transaction. Only the SHA-256 is stored.
- `worker_leased_job_id()` checks the lease and share-locks the job until commit, so a write that passed cannot race a takeover, cancellation or deletion. After losing the lease every write fails.
- An expired lease can be claimed again. A crash on the last attempt fails the job.
- Retries wait about 1, 5 and 30 minutes. An attempt cannot renew its lease beyond 2 hours.
- A job completes only if every page has a result. Its content then replaces the previous extraction.

**Deletion:** a trigger on `documents.deleted_at` cancels the job and deletes extracted content in the same transaction, whichever code path deletes the document.

**Downgrade** refuses to run while any job or processed document exists.

**Residual risks:**
- A compromised worker can claim any queued job, so it can reach queued documents one lease at a time.
- ~~A rejected row can appear, with document text, in PostgreSQL's error log.~~ Settled in Phase 5, milestone 5.0.
- `patramiq_worker` and `patramiq_broker` have no credentials or `pg_hba.conf` checks yet; those come with their services.

### Phase 5, milestone 5.0 — Security prerequisites (2026-12-23)
The Phase 5 architecture (chunking, embeddings, Qdrant indexing) was approved on 2026-12-23. This milestone only removes blockers: **there is no chunking, embedding, collection or migration yet.** Where that architecture differs from sections 1, 4 and 7 above, it applies; in particular, the embedding model will run in its own isolated container, not in the worker.

- **Document text in logs.**
  - *PostgreSQL:* `log_error_verbosity=terse` drops `DETAIL` and `CONTEXT`, which quote rejected rows, JSON input and parameters. Runtime roles cannot change it.
  - *Application:* a second path was found. The driver's exception carries the same `DETAIL`, and the JSON logger wrote exception text. Database and validation errors are now logged as type, SQLSTATE, table and constraint only.
- **Qdrant credentials.** The API held the admin key. It now gets a read-only token for one collection. Tokens are signed with a separate secret, a token without an `access` claim is refused, and staging/prod refuse to start with a stronger credential.
- **Extraction contract** for tables and charts: `docs/extraction-contract.md`.

**Residual risks:**
- SQL text is still logged with errors, and a failed cast can quote its input in the main message. Values must therefore always be bound with their real type, as all current code does.
- Exceptions from other libraries keep their message. Code that handles document text must not put it in one.
- Qdrant tokens limit collections, not workspaces. Tenant isolation inside a collection remains the backend's job.
- The Qdrant JWT secret can sign a token for any access. It is as sensitive as the admin key.
- Qdrant still uses plain HTTP in dev. TLS remains a staging/production requirement.

### Phase 5, milestone 5.1 — Chunk and indexing schema (2026-12-23)
Migration `0006`, the `patramiq_indexer` role, models and a repository. **There is no chunker, embedder, indexer process, Qdrant collection or endpoint yet**, and no embedding space is configured, so nothing is queued in practice.

| Table | Holds |
|---|---|
| `embedding_spaces` | A fixed combination of model, revision, dimension and encoding, with its collection. At most one is active; the identity cannot be changed |
| `embedding_jobs` | Indexing (`index`) and vector removal (`purge`) work, with the same lease rules as `processing_jobs`. At most one active job per document and space |
| `document_chunks` | Chunk text, section path, pages, token count. The id is derived from extraction, profile, position and content, and is also the Qdrant point id |
| `document_chunk_sources` | The elements, and table rows, each chunk came from |

**Access:**
- `patramiq_app` reads its workspaces' rows (no lease data). It writes nothing directly; `app_request_indexing` checks the editor role itself.
- `patramiq_indexer` has no login yet. It reads the pages and elements, and inserts the chunks, of the extraction whose live lease it holds. It cannot see `documents`, any job table or users.
- The extraction worker and the broker gain nothing.

**Rules enforced by the database:**
- A job completes only if the vector count reported by the indexer equals the number of chunks (zero for a purge).
- Composite foreign keys stop a chunk from citing another document's elements.
- The lease check share-locks the document, so an extraction that finishes meanwhile waits instead of deadlocking.
- **Downgrade** refuses while any indexing job exists: the rows are the only record of which vectors to remove.

**Deviations from the approved plan:**
- `document_chunk_sources` has no `page_number`. The page is joined through the element, so a citation cannot disagree with its source.
- The purge delay counts from the last activity of *any* indexing attempt for the document, not only of a cancelled one.

**Residual risks:**
- The vector count is the indexer's word. A compromised indexer can report a false one; reconciliation (5.4) compares the ids.
- A compromised indexer can claim any queued job of a space, so it can read queued documents one lease at a time.
- A purge that fails 10 times stays `failed` and keeps the tombstone. Milestone 5.5 must add a way to restart it, and to close purge jobs when a retired space's collection is dropped.

### Phase 5, milestone 5.2 — Chunker (2026-12-23)
`app/services/chunking/` turns extracted elements into chunks. Rules and limits: [chunking.md](chunking.md). **Nothing calls it yet**; the indexer comes in 5.4. `tokenizers` is a separate dependency group and is not in the API image.

**Security:**
- Document text is data only. Errors carry a code, never content.
- Work is bounded: a chunk limit, a limit on characters per token, capped runs of combining marks, and sentence splitting in linear time.
- The tokenizer file is loaded only if its SHA-256 matches, and its own truncation setting is switched off.

**Deviations from the approved plan:**
- **Page numbers:** the plan ignored all digits when comparing headers. That would have deleted `Chapter 2` after `Chapter 1`, or a total at the end of each page. Digits are now ignored only in labelled page numbers (`Page 3 of 9`, `पृष्ठ ३`) and in lone numbers that advance with the page.
- **Table header:** columns are repeated inside every row (`Column: value`) instead of as a separate header line.

**Residual risks:**
- Chunk quality on real Patram output is unknown.
- A footer that combines a page number with other changing text is not recognised and stays in the chunks.

### Phase 4, milestones 4.2–4.5 — Renderer, normaliser, worker, API (2026-12-25)
Page rendering, parsing, the extraction worker, the storage broker and the endpoints. How they work: [processing.md](processing.md). Step 4.6, Patram, uses BharatGen's API through a gateway container instead of an own GPU host ([processing.md](processing.md#patram)). Without that overlay the text is made up by a fixture provider, which staging and production refuse.

**Review of file access:** the worker has no access to the storage volume. A broker hands it one open file per live lease.

**Residual risks:**
- Hindi text without an embedded font is rendered with misplaced vowel signs. Such pages carry a warning.
- The normaliser was built against the database contract, not against real Patram output.

### Phase 5, milestones 5.3–5.6 — Embedder, indexer, API, evaluation tool (2026-12-25)
How they work: [indexing.md](indexing.md) and [evaluation.md](evaluation.md).

**Decision that replaces item 3 of the early decisions above:** the embedding model runs in its own container without network or secrets, not inside the worker.

**Deviations from the approved plan:**
- One operator command, `scripts/manage_index.py`, covers spaces and reconciliation.
- There is no remote provider for Param2 yet, because its request format is only in the gated files.
- There is no daily embedding budget, because only a local model can be used.
- Deletions name exact ids: Qdrant's strict mode was found not to cover deletions by filter.

**Not measured:** quality, speed and memory with real E5 weights. The 1.5 GB memory limit is an estimate.

**Not done:** 5.6 needs a dataset checked by people, and 5.7 (end to end on real documents) needs 4.6.

### Phase 6, milestone 6.1 — Query processing and keyword search (2026-12-25)
The revised Phase 6 architecture was approved on 2026-12-25. How this part works: [rag.md](rag.md). Migration `0008` adds the generated column `document_chunks.search_vector`. There is no endpoint yet.

**Deviations from the approved plan:**
- Punctuation is turned into spaces when text is indexed, so a date matches with any separator. The plan listed each separator as an alternative spelling.
- Ranking uses `ts_rank` instead of `ts_rank_cd`, and each search vector is unpacked once. The first version exceeded the 15 s statement limit on 100,000 chunks; this one took 0.9 to 2.7 s.

**Residual risks:**
- Keyword search time grows with the number of chunks searched, and parallel questions have not been measured.
- The word lists for language and stop words were written by an AI model and not reviewed by a Hindi speaker.

### Phase 6, milestone 6.2 — Semantic and hybrid search (2026-12-25)
`services/rag/retrieval.py` joins semantic and keyword search. The API container now mounts the embedder's socket, read-only. There is still no endpoint. How it works, and the measured delay while documents are being indexed: [rag.md](rag.md).

**Deviations from the approved plan:**
- The text of all hits (at most 60) is loaded before the best 20 are chosen, not after. Useless vectors and repeated text therefore cannot take the place of real passages.
- The API asks the embedder which model it runs before every question. Its reply to a question does not say so, and a restart could have changed it.
- The settings of the embedder are one class, shared by the API and the indexer.

**Residual risks:**
- A question waits for the indexing batch that is running. On a slower machine that could exceed the 5 s limit and give a 503.
- Many questions at once have not been measured. They share one embedder and the API's 10 database connections.
- A compromised API can now also keep the embedder busy. It could already read the text it may send.
- Retrieval quality is unmeasured until the reviewed dataset exists (6.6).

### Phase 6, milestones 6.3–6.5 — Checked answers, language model, endpoint (2026-12-25)
`POST /api/v1/chat/ask` answers a question with page citations or abstains. How it works: [rag.md](rag.md). Migration `0009` adds `ask_requests` and two functions. The only new dependency is Anthropic's SDK. The reply schema has no free answer text, which replaces the schema in section 6.

**Deviations from the approved plan:**
- A crashed question counts as running for 6 minutes, not 2, because a request may be configured to last 5.
- Similar passages are not skipped as redundant, only contained ones.
- Links in a claim are checked against the quotes as well.
- If any quote of a claim is wrong, the whole claim is removed, even if another quote is right.
- Usage of a deleted user is deleted with the account.

**Evidence:** two tenants with the same documents, a user who belongs to both, planted vectors, access lost during the model call, races for each limit, and an instruction hidden in a document. 16 checks were removed on purpose, one at a time, and tests failed every time.

**Residual risks:**
- **The real model has never been called.** All tests use a fake one or a fake transport.
- The API holds the Anthropic key and has internet access. Production needs an outbound allowlist.
- A quote can be real and still not support its claim.
- A question may occupy a request for up to 75 s.

### Phase 6, milestone 6.6 — Evaluation of answers, tool only (2026-12-25)
[evaluation.md](evaluation.md) describes the tool. **Nothing has been measured**, so there is no relevance threshold, no choice between models and no decision about a reranker. A reranker was therefore not built.

**Milestone 6.7** (real documents from upload to answer) needs the Patram adapter (4.6) and a decision about sending users' documents to Anthropic.
