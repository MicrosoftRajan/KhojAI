# Document processing (Phase 4)

**Status:** works with Patram 1.5 through BharatGen's API ([below](#patram)), tried so far with one made-up page. Without the Patram overlay, a **fixture provider returns made-up text**.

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

## Patram

```bash
docker compose -f infrastructure/docker-compose.yml -f infrastructure/docker-compose.patram.yml \
  --profile processing --profile indexing up -d --build --wait
```

Put the key into `infrastructure/secrets/patramiq_patram_api_key` first. **Page images, excerpts and questions go to BharatGen, whose retention we do not know: use only public or made-up documents.** Documents extracted with the fixture keep their made-up text until they are processed again.

`patram-gateway` (uid 10008) is the only holder of the key. It has no database or storage, and its own network. The ingestion worker (still without internet) may send it a page image, the API a question; address, model, page prompt and answer schema are fixed in [`patram_gateway.py`](../backend/app/workers/patram_gateway.py). Docker does not limit its network to one address: in production, a firewall must.

| Gateway status | For a page | For a question |
|---|---|---|
| `rate_limited`, `busy`, `unavailable` | Job retried later | Asked once more, then 503 |
| `budget`, `misconfigured` | Job retried later | 503 |
| `rejected`, or cut off at the token limit | Job fails, because the same request would fail and be paid again | 503 |

**Answers.** Patram does not quote reliably and fails with a strict JSON format, so [`patram_provider.py`](../backend/app/services/llm/patram_provider.py) lets it answer in plain sentences with line numbers, finds the line that carries each sentence and quotes that. The usual checks then apply. Hindi questions about English text are translated first, and answers afterwards.

**Known limits**, from 41 questions on one 7-page English document (26 December 2026), not a measurement:
- English was right in 32 of 32 questions, including the unanswerable ones: 18 were used to design it (run on its prototype), 14 were new. One "Yes" should have been a "No", although the sentence after it was right.
- Hindi is weaker: awkward wording, and some answers are missed. Hinglish is answered in Devanagari or not at all.
- The check proves that the quote is real and has the same figures, not that it supports the sentence. A wrong sentence without figures can pass.
- Contradictions between documents are not reported.
- One page uses about 3,900 tokens, an English question about 1,600. Scans, handwriting and long documents are untested.

## Tests

- `tests/integration/test_ingestion.py`: pipeline and broker logic against real PostgreSQL.
- `tests/integration/test_processing_api.py`: roles, tenants, limits, leakage.
- `tests/sandbox/test_render_isolation.py`, `test_processing.py`: the real containers.
