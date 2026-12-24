"""Alembic environment (async, asyncpg, migrator role only)."""

from __future__ import annotations

import asyncio
from logging.config import fileConfig

from alembic import context
from sqlalchemy.engine import Connection

import app.db.models  # noqa: F401  (registers tables on Base.metadata)
from app.db.base import Base
from app.db.migration_settings import MigrationSettings

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata
settings = MigrationSettings()
# Exposed to revision scripts (e.g. the runtime role that receives grants).
config.attributes["app_db_role"] = settings.app_db_role
config.attributes["worker_db_role"] = settings.worker_db_role
config.attributes["broker_db_role"] = settings.broker_db_role
config.attributes["indexer_db_role"] = settings.indexer_db_role
# Explicit owner of schema objects (functions are re-owned to it in 0002).
config.attributes["owner_role"] = settings.migrator_db_user


def _run(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
        transaction_per_migration=True,
    )
    with context.begin_transaction():
        context.run_migrations()


async def _run_async() -> None:
    engine = settings.create_engine()
    try:
        async with engine.connect() as conn:
            await conn.run_sync(_run)
    finally:
        await engine.dispose()


if context.is_offline_mode():
    raise SystemExit("Offline SQL generation is disabled; run migrations against a database.")

asyncio.run(_run_async())
