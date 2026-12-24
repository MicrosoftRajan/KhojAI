# Indexing (Phase 5)

**Status:** works from upload to vectors, in tests with a tiny stand-in model. **Not measured yet:** quality with the real E5 model. Until Phase 4 has a real extraction provider, the indexed text is made up.

```
 extraction completed ──(database trigger)──► embedding_jobs
                                                   │ claim + lease
                                                   ▼
   PostgreSQL ◄── chunks ──────────────────────  indexer ── text ──► embedder   (Unix socket)
   Qdrant     ◄── vectors, ids, page numbers ──     │ ◄── vectors ──
                                                   ▼
                                   counts equal → job completed
 document deleted ──(trigger)──► purge job ──► vectors removed, then proven gone
```

## Who holds what

| Container | uid | Database role | Qdrant | Network | Files |
|---|---|---|---|---|---|
| `indexer` | 10006 | `patramiq_indexer` | Read-write token, one collection | Internal `data` only | Tokenizer, read-only |
| `embedder` | 10007 | None | None | **None** | Model, read-only |
| `index-admin` (one-shot) | 10001 | `patramiq_migrator` | Admin key | Internal `data` only | None |

- **Embedder:** accepts only the API's and the indexer's uid. It checks the SHA-256 of the model files before loading them. Text that is too long is refused, never cut.
- **Qdrant holds no text**, file names or section titles. A search hit is only a hint: the caller must load the chunk from PostgreSQL under row-level security.
- Only `app/services/vectorstore/chunk_index.py` may read or write vectors. A test enforces it. Every search names one workspace and a list of documents.
- Qdrant's strict mode rejects searches, scrolls and counts without a workspace. **It does not cover reads by id or deletions by filter** (tested on 1.21.0), so the code never reads by id and deletes only exact ids.

## Leases and failures

PostgreSQL refuses every write after a lease is lost. Qdrant cannot check leases, so the indexer renews its lease right before each Qdrant write. A write that still arrives late is either identical or has no chunk row, and is then never shown.

| Problem | Reaction |
|---|---|
| Embedder or Qdrant unreachable, or a batch fails | The job is retried after about 1, 5 and 30 minutes (4 attempts). Vectors already stored are not computed again |
| Counts of chunks and vectors differ | Same |
| Text too long, wrong number or size of vectors, bad extraction | The job fails; no retry |
| Indexer killed | Another attempt starts when the lease expires (120 s) |
| Document extracted again | Old chunks disappear at once. The document cannot be found until it is indexed again |
| Document deleted | Text is gone at once. Vectors follow after any old lease has expired |

## Setting it up

```bash
C="docker compose -f infrastructure/docker-compose.yml"

(cd backend && uv run python scripts/fetch_model.py --model me5-small)   # 490 MB, once
bash backend/scripts/dev_bootstrap.sh                                    # adds missing secrets
$C up -d --build --wait postgres qdrant
# Existing databases only:
$C exec -u postgres postgres sh /docker-entrypoint-initdb.d/20-processing-roles.sh
$C exec -u postgres postgres sh /docker-entrypoint-initdb.d/30-indexer-role.sh
$C exec -u postgres postgres sh /docker-entrypoint-initdb.d/40-service-logins.sh

$C up -d --build --wait
$C run --rm migrate
$C run --rm index-admin create --model me5-small
$C run --rm index-admin activate me5-small-v1 --allow-missing
$C run --rm index-admin backfill me5-small-v1
$C --profile processing --profile indexing up -d --build
```

## Operations

| Command (`run --rm index-admin …`) | Effect |
|---|---|
| `list` | Spaces, and how many documents each one lacks |
| `create --model M [--version N]` | New collection and space, `building`. It receives every new document |
| `backfill SPACE` | Queues every document the space lacks |
| `activate SPACE` | Search uses this space. Refused while documents are missing, unless `--allow-missing` |
| `retire SPACE` | No more indexing into it. Refused for the active space |
| `reconcile SPACE [--apply]` | Compares PostgreSQL and Qdrant both ways. With `--apply`: removes orphans, queues gaps, restarts failed purges |

**Changing the model:** `create`, run an indexer for the new model, `backfill`, evaluate, `activate`. The old space goes back to `building` and stays complete, so activating it again is the rollback.

**Tokens name a collection.** Before switching, mint tokens for the new one (`backend/scripts/mint_qdrant_token.py`): `r` for the API, `rw` for the indexer. The API also needs the new `PATRAMIQ_EMBEDDING_MODEL`; until it restarts, questions get a 503. An indexer works only on spaces of its own model.

## Limits

- **Memory:** the embedder may use 1.5 GB. With E5 small it used 0.9 GB after batches of 16 texts of 414 tokens. The largest possible batch, 16 x 512, was not measured.
- **Speed:** such a batch took 2.1 s (median) on 2 CPUs of the development Mac.
- A document may have 10,000 chunks. An embedding request may hold 16 texts.
- The indexer's Qdrant token covers the whole collection. A compromised indexer could damage other workspaces' vectors, but not read text from Qdrant.
- Vectors can reveal something about their text. Encrypt the Qdrant volume in production.
- Qdrant uses plain HTTP in development. Staging and production refuse to start without HTTPS.

## Tests

- `tests/unit/test_embeddings.py`, `test_vector_boundary.py`
- `tests/integration/test_index_pipeline.py`: real PostgreSQL and a disposable Qdrant.
- `tests/sandbox/test_zz_indexing.py`: the real containers with a tiny model.

Model comparison: [evaluation.md](evaluation.md).
