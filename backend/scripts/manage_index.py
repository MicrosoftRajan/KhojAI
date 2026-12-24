"""Embedding spaces and the vector index: create, fill, switch, check. For operators.

    docker compose -f infrastructure/docker-compose.yml run --rm index-admin list
    ... index-admin create --model me5-small [--version 1]
    ... index-admin backfill SPACE
    ... index-admin activate SPACE [--allow-missing]
    ... index-admin retire SPACE
    ... index-admin reconcile SPACE [--apply]      # dry run by default

Uses the migrator password and Qdrant's admin key. After switching to a space with another
collection, the API and the indexer need tokens for it (scripts/mint_qdrant_token.py).
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.db.migration_settings import MigrationSettings
from app.services.embeddings.catalog import CATALOG
from app.services.embeddings.fake import FAKE_SPEC
from app.services.indexing import operations as ops
from app.services.vectorstore.chunk_index import VectorStoreError
from app.services.vectorstore.qdrant_provider import create_qdrant_client
from app.workers.settings import IndexAdminSettings

MODELS = {name: entry.spec for name, entry in CATALOG.items()}


async def _run(args: argparse.Namespace) -> None:
    settings = IndexAdminSettings()
    engine = MigrationSettings().create_engine()
    client = create_qdrant_client(settings)
    try:
        if args.command == "list":
            for space, missing in await ops.list_spaces(engine):
                print(f"{space.slug}: {space.status}, {space.collection}, {missing} missing")
        elif args.command == "create":
            models = MODELS if settings.is_production_like else {**MODELS, "fake": FAKE_SPEC}
            if args.model not in models:
                raise ops.OperationError(f"unknown model; choose from {', '.join(sorted(models))}")
            space = await ops.create_space(
                engine, client, args.model, models[args.model], args.version
            )
            print(f"{space.slug}: {space.status}, {space.collection}")
        elif args.command == "backfill":
            print(f"queued: {await ops.backfill(engine, args.space)}")
        elif args.command == "activate":
            missing = await ops.activate(engine, args.space, allow_missing=args.allow_missing)
            print(f"active: {args.space} ({missing} documents missing)")
        elif args.command == "retire":
            await ops.retire(engine, args.space)
            print(f"retired: {args.space}")
        else:
            report = await ops.reconcile_index(engine, client, args.space, apply=args.apply)
            print(f"{'applied' if args.apply else 'dry-run'}: {report}")
    finally:
        await client.close()
        await engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list")
    create = commands.add_parser("create")
    create.add_argument("--model", required=True)
    create.add_argument("--version", type=int, default=1, choices=range(1, 100), metavar="N")
    for name in ("backfill", "activate", "retire", "reconcile"):
        commands.add_parser(name).add_argument("space")
    commands.choices["activate"].add_argument("--allow-missing", action="store_true")
    commands.choices["reconcile"].add_argument("--apply", action="store_true")
    try:
        asyncio.run(_run(parser.parse_args()))
    except (ops.OperationError, VectorStoreError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
