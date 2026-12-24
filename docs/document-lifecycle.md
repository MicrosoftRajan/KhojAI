# Document lifecycle (Phase 3)

## Statuses

The database CHECK constraint allows the full lifecycle. **Phase 3 implements only `uploaded → deleting → deleted`.** Nothing pretends that processing has happened.

| Status | Meaning | Set by |
|---|---|---|
| `uploaded` | Bytes validated (signature, PDF structure, page count, not encrypted) and stored; the row is committed | Upload (Phase 3) |
| `queued` / `processing` / `completed` / `failed` | Processing state. The database rules exist (migration `0005`), but no endpoint or worker uses them yet | Phase 4, later steps |
| `deleting` | Removed from the API; byte removal pending or failed | `DELETE` (Phase 3) |
| `deleted` | Bytes removed; metadata tombstone kept until the retention purge | `DELETE` or the reconciler |

**Invariant (enforced in the DB):** `status ∈ {deleting, deleted}` ⇔ `deleted_at IS NOT NULL`.

`page_count` comes from structural validation, which counts pages without extracting anything. It is not OCR or text extraction.

## Transitions

```
(upload validated) ──► uploaded ──DELETE──► deleting ──bytes removed──► deleted ──90 days──► (row purged)
                                                │                                    ▲
                                                └── byte removal failed ──reconciler─┘
```

## Upload failure handling

| Failure | Effect |
|---|---|
| Rejected before the body is read (auth, role, media type, declared size, throttle) | Nothing written |
| Rejected while streaming (size, timeout, signature, client disconnect) | Staging file removed in `finally` |
| Probe service missing, busy or silent | 503 `validation_unavailable`, staging removed, no row; never parsed in the API |
| Rejected by the isolated probe (malformed, encrypted, page limit, crash or resource kill) | Staging file removed |
| Duplicate (pre-check, or the unique-index race) | Promoted object removed, then 409 with the existing id |
| Storage failure | 503 `storage_unavailable`, staging removed, no row |
| Database failure after promotion | Promoted object removed, then a generic 500 |
| Process crash between promotion and insert | An orphan object remains; the reconciler removes it once it is older than 1 hour |

## Deletion failure handling

`DELETE` works in three steps:
1. Lock the row (`FOR UPDATE`) and set `deleting` and `deleted_at` in one transaction. Concurrent deletes serialise, and the loser gets 404.
2. Remove the bytes.
3. Set `deleted`.

The API responds **204** as soon as step 1 commits, because the document is already invisible. If step 2 fails:
- the row stays `deleting`;
- a `delete_storage_failed` audit event and an error log are written;
- the reconciler retries later.

## Chunks and vectors

The database rules exist (migration `0006`), but no indexer or endpoint uses them yet. `documents.status` describes extraction only; indexing has its own status in `embedding_jobs`.

- **Extraction completes:** older indexing work is cancelled (`superseded`) and one job is queued for each embedding space in use. The old chunks disappear in the same transaction, so the document is not searchable until it is indexed again.
- **Document deleted:** chunks and extracted text are deleted in the same transaction. A purge job is queued for each space that may hold vectors. It starts up to 11 minutes later, once no indexer can still hold a lease. Vectors contain no text.

## Reconciliation and retention: `scripts/reconcile_storage.py`

The reconciler runs with the **migrator** credentials and the storage volume, never inside the API. It is a dry run by default; `--apply` makes changes.

```bash
docker compose -f infrastructure/docker-compose.yml run --rm reconcile            # report only
docker compose -f infrastructure/docker-compose.yml run --rm reconcile --apply    # act
```

1. Finishes `deleting` rows: removes the bytes, then sets `deleted`.
2. Removes staging files abandoned for more than 1 hour.
3. Removes **orphan** objects (no live or `deleting` row references them) older than `--orphan-age-s` (default 3600, minimum 600). The age guard avoids racing an in-flight upload.
4. Hard-deletes `deleted` tombstones older than `--purge-days` (default **90**, minimum 30), writing a `purged` audit event for each. A tombstone stays while a vector purge for it is unfinished.

Recommended schedule: daily (cron or a Kubernetes CronJob).

## Retention policy

| Data | Retention |
|---|---|
| File bytes | Removed immediately on delete |
| Document metadata row | Tombstone kept for 90 days after deletion (audit, accidental-deletion investigation), then purged |
| `document_events` audit rows | **Kept indefinitely; nothing deletes them.** Only ids, reason codes and HMAC-pseudonymised IPs, no content |

**Proposed for `document_events` (needs approval, not implemented):** keep `upload_attempt` and `upload_throttled` for 30 days (the throttle needs 1 hour) and everything else for 365 days. Any purge would be a separate migrator-run command that is a dry run by default, like the reconciler. Rejected uploads are not rate-limited and each adds a row, so this table can grow quickly under abuse.
