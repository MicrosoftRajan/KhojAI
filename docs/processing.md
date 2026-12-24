# Document processing (Phase 4)

**Status:** the whole path works with a **fixture provider that returns made-up text**. The adapter for the real model (Patram) is not written, because its prompts and output format are only in files that need an accepted licence.

```
 API ── queue (PostgreSQL) ──► ingestion-worker ──► storage-broker   the one leased PDF, as an open file
                                     │ ──────────► pdf-render        one page → pixels → PNG
                                     │ ──────────► provider          PNG → HTML
                                     ▼
                               normaliser ──► document_pages, document_elements
```

## Who holds what

| Container | uid | Database role | Storage | Network | Other secrets |
|---|---|---|---|---|---|
| `ingestion-worker` | 10005 | `patramiq_worker` | None | Internal `data` only | None |
| `storage-broker` | 10001 | `patramiq_broker` | Read-only | Internal `data` only | None |
| `pdf-render` | 10004 | None | None | **None** | None |

All three have a read-only filesystem, no capabilities and memory and process limits.

- **Broker:** the worker sends its lease token and gets one open, read-only file back, after its size and SHA-256 were checked. It accepts only the worker's uid. The worker never sees a path or another document.
- **Renderer:** the isolation of `pdf-probe` (see [storage-security.md](storage-security.md)): one new process per page, limits and a seccomp allowlist before any PDF byte is parsed. It returns raw pixels, and the supervisor builds the PNG.
- **Normaliser:** model output is untrusted. It is parsed as data, reduced to the element kinds of the database, and limited in size. Scripts and styles are dropped. Cut-off or malformed output fails the page instead of being stored incomplete.

## Leases and failures

- The lease lasts 120 s and is renewed every 30 s. The database checks it on **every** write. A worker that loses it, or cannot reach the database until it would have expired, stops all work on the document.
- Finished pages are kept, so a later attempt only repeats the missing ones.

| Problem | Reaction |
|---|---|
| Provider busy, slow, or its answer was cut off | Up to 3 tries for the page, then the job is retried after about 1, 5 and 30 minutes (4 attempts) |
| Provider, renderer or broker unreachable | The attempt stops at once and is retried later |
| Page cannot be rendered, file missing or changed | The job fails; no retry |
| Worker stopped | Finishes the pages in progress and hands the job back |
| Worker killed | Another attempt starts when the lease expires |

Error codes are short fixed words. Provider messages and document text are never stored as errors or logged.

## Page warnings

| Warning | Meaning |
|---|---|
| `substituted_fonts` | A font was not embedded. Noto Sans Devanagari replaced it, and **PDFium does not place Hindi vowel signs correctly** in that case |
| `unreadable_images` | A scan or picture could not be decoded. If nothing else was found, the page is `unreadable`, not blank |
| `tables_as_text` | A table did not fit the table format and was stored as plain text |

## Running it

```bash
docker compose -f infrastructure/docker-compose.yml --profile processing up -d --build
```

**An existing database needs this once**, after `bash backend/scripts/dev_bootstrap.sh` has created the new passwords:

```bash
docker compose -f infrastructure/docker-compose.yml up -d postgres
docker compose -f infrastructure/docker-compose.yml exec -u postgres postgres \
  sh /docker-entrypoint-initdb.d/40-service-logins.sh
docker compose -f infrastructure/docker-compose.yml run --rm migrate
```

Staging and production refuse to start with the fixture provider.

## Tests

- `tests/integration/test_ingestion.py`: pipeline and broker logic against real PostgreSQL.
- `tests/integration/test_processing_api.py`: roles, tenants, limits, leakage.
- `tests/sandbox/test_render_isolation.py`, `test_processing.py`: the real containers.
