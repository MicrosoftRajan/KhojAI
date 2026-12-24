"""Storage/database reconciliation and retention (runs as the migrator role, never the API).

1. ``deleting`` rows: remove the bytes, then mark ``deleted`` (finishes partial deletes).
2. Abandoned staging files older than ``orphan_age_s``: removed.
3. Orphan objects (no live/deleting row references them, e.g. a crash between promote and
   insert) older than ``orphan_age_s``: removed. The age guard avoids racing an in-flight
   upload, which promotes its object just before inserting the row.
4. ``deleted`` tombstones older than ``purge_days``: hard-deleted (audit row ``purged``), but
   not while a vector purge is unfinished: its job is the only record of what to remove.

Dry run by default: with ``apply=False`` nothing is changed and the report shows what
would happen.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from anyio import to_thread
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.services.storage import StorageBackend, StorageError

MIN_PURGE_DAYS = 30


@dataclass
class ReconcileReport:
    finished_deletes: int = 0
    failed_deletes: int = 0
    stale_staging: int = 0
    orphans: int = 0
    purged: int = 0
    errors: list[str] = field(default_factory=list)


async def reconcile(
    engine: AsyncEngine,
    storage: StorageBackend,
    *,
    apply: bool,
    purge_days: int = 90,
    orphan_age_s: float = 3600,
) -> ReconcileReport:
    if purge_days < MIN_PURGE_DAYS:
        raise ValueError(f"purge_days must be >= {MIN_PURGE_DAYS}")
    report = ReconcileReport()

    # 1. Finish partial deletes.
    async with engine.connect() as conn:
        pending = (
            await conn.execute(
                text("SELECT id, storage_key FROM documents WHERE status = 'deleting'")
            )
        ).all()
    for doc_id, key in pending:
        if not apply:
            report.finished_deletes += 1
            continue
        try:
            await to_thread.run_sync(storage.delete, key)
        except StorageError as exc:
            report.failed_deletes += 1
            report.errors.append(f"delete {doc_id}: {exc}")
            continue
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "UPDATE documents SET status = 'deleted', updated_at = now() "
                    "WHERE id = :id AND status = 'deleting'"
                ),
                {"id": doc_id},
            )
        report.finished_deletes += 1

    # 2. Abandoned staging files.
    for name in await to_thread.run_sync(lambda: list(storage.iter_stale_staging(orphan_age_s))):
        report.stale_staging += 1
        if apply:
            await to_thread.run_sync(storage.remove_staging, name)

    # 3. Orphan objects.
    async with engine.connect() as conn:
        referenced = {
            row[0]
            for row in (
                await conn.execute(
                    text("SELECT storage_key FROM documents WHERE status <> 'deleted'")
                )
            ).all()
        }
    cutoff = time.time() - orphan_age_s
    objects = await to_thread.run_sync(lambda: list(storage.iter_keys()))
    for key, mtime in objects:
        if key in referenced or mtime >= cutoff:
            continue
        report.orphans += 1
        if apply:
            try:
                await to_thread.run_sync(storage.delete, key)
            except StorageError as exc:
                report.errors.append(f"orphan: {exc}")

    # 4. Retention purge of tombstones.
    before = datetime.now(UTC) - timedelta(days=purge_days)
    async with engine.begin() as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT id, workspace_id FROM documents d "
                    "WHERE status = 'deleted' AND deleted_at < :before AND NOT EXISTS ("
                    "SELECT 1 FROM embedding_jobs j WHERE j.document_id = d.id "
                    "AND j.operation = 'purge' AND j.status <> 'completed')"
                ),
                {"before": before},
            )
        ).all()
        report.purged = len(rows)
        if apply and rows:
            ids = [r[0] for r in rows]
            await conn.execute(text("DELETE FROM documents WHERE id = ANY(:ids)"), {"ids": ids})
            for doc_id, workspace_id in rows:
                await conn.execute(
                    text(
                        "INSERT INTO document_events (id, kind, workspace_id, document_id, "
                        "reason, created_at) VALUES (:id, 'purged', :ws, :doc, "
                        "'retention', clock_timestamp())"
                    ),
                    {"id": uuid.uuid4(), "ws": workspace_id, "doc": doc_id},
                )
    return report
