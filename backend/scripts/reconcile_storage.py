"""Reconcile document storage with the database and apply the retention policy.

Runs with the migrator credentials and the storage volume (never from the API):

    docker compose -f infrastructure/docker-compose.yml run --rm reconcile            # dry run
    docker compose -f infrastructure/docker-compose.yml run --rm reconcile --apply

See app/services/documents/reconcile.py for what each step does.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.db.migration_settings import MigrationSettings
from app.services.documents.reconcile import MIN_PURGE_DAYS, reconcile
from app.services.storage.local import LocalStorageBackend


async def _run(args: argparse.Namespace) -> int:
    engine = MigrationSettings().create_engine()
    try:
        report = await reconcile(
            engine,
            LocalStorageBackend(args.storage_root),
            apply=args.apply,
            purge_days=args.purge_days,
            orphan_age_s=args.orphan_age_s,
        )
    finally:
        await engine.dispose()
    mode = "applied" if args.apply else "dry-run"
    print(
        f"{mode}: finished_deletes={report.finished_deletes} "
        f"failed_deletes={report.failed_deletes} stale_staging={report.stale_staging} "
        f"orphans={report.orphans} purged={report.purged}"
    )
    for err in report.errors:
        print(f"error: {err}", file=sys.stderr)
    return 1 if report.errors else 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Reconcile document storage and database.")
    parser.add_argument("--apply", action="store_true", help="make changes (default: dry run)")
    parser.add_argument("--purge-days", type=int, default=90)
    parser.add_argument("--orphan-age-s", type=float, default=3600)
    parser.add_argument(
        "--storage-root",
        type=Path,
        default=Path(os.environ.get("PATRAMIQ_STORAGE_LOCAL_ROOT", "/var/lib/patramiq/storage")),
    )
    args = parser.parse_args()
    if args.purge_days < MIN_PURGE_DAYS:
        parser.error(f"--purge-days must be >= {MIN_PURGE_DAYS}")
    if args.orphan_age_s < 600:
        parser.error("--orphan-age-s must be >= 600 (avoid racing in-flight uploads)")
    return asyncio.run(_run(args))


if __name__ == "__main__":
    raise SystemExit(main())
