# Document storage security (Phase 3)

## Interface

`app/services/storage/base.py` defines `StorageBackend`:
- `open_staging`
- `promote` (atomic, never overwrites)
- `delete` (idempotent)
- `exists`
- `iter_keys`
- `iter_stale_staging` and `remove_staging`

API routes never touch storage directly; only `DocumentService` and the reconciler use it. `LocalStorageBackend` (`app/services/storage/local.py`) is the only implementation.

## Keys

- Format: `{workspace_uuid}/{32 url-safe chars}.pdf`, from `secrets.token_urlsafe(24)`, which gives **192 bits** of randomness. Keys are unpredictable and unrelated to the filename.
- Every key is validated against a strict regex before any path is built, so `..`, separators, NUL bytes, absolute paths and wrong extensions are impossible.
- Keys and paths are **never** returned to clients or logged. The client-supplied filename is NFKC-normalised and stripped of path components and control/bidi characters. It is stored **for display only** and never used in a filesystem operation.

## Local backend defences

| Threat | Defence |
|---|---|
| Public exposure | The root is a dedicated Docker volume (`doc_storage` at `/var/lib/patramiq/storage`). Nothing serves it, and there is no download endpoint in Phase 3 |
| Loose permissions | Root and directories are `0700`, files `0600`, set explicitly (umask-independent). At startup the root must be owned by the service uid; a loose mode is tightened |
| Symlinked root | Startup refuses (`O_NOFOLLOW` + `O_DIRECTORY`) |
| Symlink planted under the root (workspace dir, staging dir or file) | Each component is opened relative to a directory fd with `O_NOFOLLOW`. Writes and deletes through a symlinked directory fail closed; symlinked files are never followed, never counted as stored objects, and never deleted through |
| Overwrite or replace | Promotion uses `linkat(2)`, which fails if the target exists (no clobbering), then removes the staging name |
| Partial writes | Uploads stream into `.staging/<random>.part` (`O_CREAT \| O_EXCL \| O_NOFOLLOW`, `0600`). The file is fsynced before promotion and always removed afterwards |
| Disk exhaustion | 50 MB per-file cap enforced on the stream, a per-user hourly upload budget, a per-process concurrency cap, and a page cap |

## Isolated PDF validation

PDFium is a large C++ parser fed with hostile files, so we assume it can be exploited. An empty environment and resource limits alone are **not** isolation. Two independent layers contain it:

```
API container (uid 10001)                    pdf-probe container (uid 10002)
 opens the staged PDF read-only               no network, secrets or storage
 passes the open descriptor ─ Unix socket ─►  supervisor ─► one new process per PDF
 validates the JSON reply  ◄───────────────   rlimits + seccomp allowlist, then parse
```

**1. The `pdf-probe` container** (`infrastructure/docker-compose.yml`, Dockerfile target `pdf-probe`)
- `network_mode: none`: no route to Postgres, Qdrant or the internet.
- No secrets, no document storage, no host paths, no Docker socket. Its only mount is an in-memory volume holding the socket; the API mounts that read-only.
- Its own uid, a read-only root filesystem, no capabilities, `no-new-privileges`, Docker's default seccomp profile, and memory (640 MB), CPU (2) and process (32) limits.
- The image has only Python, pypdfium2 and two scripts: no application code.

**2. One process per PDF** (`pdf_probe.py`)
- Sets rlimits, loads PDFium, maps the input, closes every other descriptor, then installs a **seccomp allowlist before parsing any PDF byte**. It can then only use memory, read or write descriptors it already holds, and exit. Opening files, sockets, `fork`, `execve`, `ptrace`, `kill` and executable memory kill it. It refuses to parse if the filter cannot be installed.
- Limits: 256 MB address space plus the size of the mapped file, 10 s CPU, 20 s wall clock, no file writes, no core dumps.
- Reports only load success, encryption and page count. It never renders, extracts text or runs JavaScript.

**The supervisor** (`pdf_probe_server.py`, standard library only) never parses PDFs. It accepts only the API's uid (kernel peer credentials) and exactly one read-only regular file of at most 50 MB, fixes the limits itself, runs 2 PDFs at a time, makes others wait at most 10 s, kills on timeout, and rebuilds the child's answer instead of forwarding it. If `PATRAMIQ_MAX_UPLOAD_BYTES` is raised, raise `PROBE_MAX_BYTES` with it.

**Fail closed:** if the service is missing, busy or silent, the upload gets 503 `validation_unavailable` and nothing is stored. The API never falls back to parsing locally.

**`PATRAMIQ_PDF_PROBE_MODE=subprocess`** runs the probe as a child of the API process for development and host tests. It shares the API's user, files and network, so it is **not isolation**; staging and production refuse to start with it.

**Encrypted PDFs** are always rejected (`pdf_encrypted`), including those that open with an empty password and only restrict permissions. Accepting them later would be a policy change.

**Measured** (Linux arm64, 2026-12-23): a 500-page PDF and a 50 MB PDF both validate with a 36 MB limit; at 32 MB the probe dies, which fails closed. The 256 MB default leaves headroom for complex files.

**Tests:** `backend/scripts/run_sandbox_tests.sh` attacks the real containers. The same container-level attacks run from the API container, where they must succeed, so a broken test cannot pass as isolation.

**Residual risks**
- Containers share the host kernel: a kernel exploit through the few allowed system calls could still escape. Consider gVisor or a microVM runtime in production.
- A compromised probe can lie about its own PDF (for example its page count). Nothing else trusts that value.
- Passing descriptors needs the API and probe on the same Linux host (the same pod in Kubernetes).

**Library:** pypdfium2 5.16.0 (BSD-3/Apache-2.0), bundling PDFium 161.0.8216.0; pip-audit runs in CI.

## Concurrency and resource contention

| Resource | Limit | When exceeded |
|---|---|---|
| Uploads per API process | 4 slots | Waits with **no time limit** (open, see below) |
| Validations per API process | 2 slots, 30 s wait | 503 `validation_unavailable` |
| Validations per probe container | 2 processes, 10 s wait | 503 `validation_unavailable` |

**Open:** a slow upload can hold a slot for up to 300 s, so a few slow clients can delay everyone. **Proposed:** at most 1 active upload per user, a 30 s maximum wait for a slot, and a minimum transfer rate at the reverse proxy.

## Storage quota

**Not enforced.** The hourly budget still allows one user 30 × 50 MB = 1.5 GB per hour, and registration is open. **Proposed:** a per-workspace byte limit, checked under a per-workspace lock in the same transaction that inserts the document, counting `deleting` rows until their bytes are gone. The limit needs a product decision; until then, alert on free space of the storage volume.

## Encryption at rest

**Not provided by the local backend. Production requirement:** do not store real documents until one of these is in place:
- an encrypted volume (LUKS, cloud disk encryption), which also has to cover backups; or
- the planned **encrypted object-storage backend** behind the same interface: S3/GCS with SSE-KMS, or client-side envelope encryption with per-workspace data keys.

Volume encryption protects lost disks and backups, not a compromised API process. Staging files stay local because bytes must be validated before acceptance, so the staging volume needs encryption in both cases.

## Operational notes

- The API container needs read-write access only to the storage volume; its root filesystem stays read-only.
- The `migrate` service does not mount storage. The `reconcile` service mounts storage and gets the migrator credential, so it is a privileged maintenance task.
- Back up the volume and the database together. The reconciler repairs drift (orphans and partial deletes) after a restore.
