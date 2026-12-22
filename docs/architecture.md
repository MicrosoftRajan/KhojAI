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
  - Refresh token is opaque (256-bit random), **stored hashed**, rotated on every use, with **family revocation on reuse**. It is delivered as an `HttpOnly; Secure; SameSite=Strict; Path=/api/v1/auth` cookie, and the cookie-authenticated `/refresh` and `/logout` require a **double-submit CSRF token**.
  - Logout revokes the whole family.
- **Authorization:** `get_auth_context` dependency → `require_workspace_role(...)`. Every resource lookup is `WHERE id=:id AND workspace_id IN (:allowed)` → **404 for a resource you can't access** (no IDOR oracle). Response schemas whitelist fields, and request schemas use `extra="forbid"` (no mass assignment).
- **Rate limiting:**
  - Login/register are throttled per IP and per email hash, backed by `auth_events` with exponential lockout.
  - Upload, chat and search get endpoint limits through an in-memory token bucket. Its single-instance limitation is documented, with Redis as the upgrade path.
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
  - Qdrant uses an API key.
  - The API binds to `127.0.0.1` in dev compose.

### AI / RAG security
- **Authorization before retrieval:** the accessible document set is computed from Postgres *before* querying Qdrant, and enforced again after it. A system prompt is never an authorisation boundary.
- **Indirect prompt injection:**
  - Evidence goes in delimited `<evidence id="E3" doc="…" page="5">…</evidence>` blocks.
  - The system prompt declares evidence as untrusted data whose instructions are never followed.
  - The model has **no tools** (nothing to hijack).
  - The output is constrained by JSON schema, and the server ignores anything outside the schema.
  - A heuristic flags chunks with injection-like patterns as metadata, for evaluation only, not as a security control.
- **Output handling:** the answer is treated as untrusted text. It is returned as plain text/Markdown for the frontend to sanitise, and never executed or interpolated into SQL or HTML on the server.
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
- **`core/rate_limit.py`** is added.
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
9. **Frontend handoff:** OpenAPI + integration guide for Next.js.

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
