"""Migration round-trip and model/migration drift. Named test_zz_* so it runs after the
other integration modules; it leaves the database at head."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import text

from app.db.migration_settings import MigrationSettings
from tests.integration.conftest import TABLES, _db_kwargs, _require_config

pytestmark = pytest.mark.integration

BACKEND = Path(__file__).resolve().parents[2]


def _alembic(*args: str) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "PATRAMIQ_DB_HOST": os.environ.get("PATRAMIQ_IT_DB_HOST", "localhost"),
        "PATRAMIQ_DB_PORT": os.environ.get("PATRAMIQ_IT_DB_PORT", "55432"),
        "PATRAMIQ_DB_NAME": os.environ.get("PATRAMIQ_IT_DB_NAME", "patramiq_test"),
        "PATRAMIQ_DB_SSL_ROOT_CERT": os.environ.get("PATRAMIQ_IT_DB_CA", ""),
    }
    return subprocess.run(  # noqa: S603 - fixed argv
        [sys.executable, "-m", "alembic", *args],
        cwd=BACKEND,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def _admin(*statements: str) -> None:
    async def run() -> None:
        engine = MigrationSettings(**_db_kwargs()).create_engine()
        async with engine.begin() as conn:
            for statement in statements:
                await conn.execute(text(statement))
        await engine.dispose()

    asyncio.run(run())


def test_downgrade_refuses_to_destroy_extracted_content() -> None:
    _require_config()
    _admin(
        f"TRUNCATE {TABLES} CASCADE",
        "INSERT INTO users (id, email_normalized, password_hash) "
        "VALUES (md5('z')::uuid, 'z@z.z', 'x')",
        "INSERT INTO workspaces (id, name, created_by) "
        "VALUES (md5('z')::uuid, 'z', md5('z')::uuid)",
        "INSERT INTO documents (id, workspace_id, uploaded_by, display_name, storage_key, "
        "mime_type, size_bytes, sha256, page_count, status) "
        "VALUES (md5('z')::uuid, md5('z')::uuid, md5('z')::uuid, 'z', 'z', "
        "'application/pdf', 1, sha256('z'), 1, 'completed')",
    )
    result = _alembic("downgrade", "0004")
    assert result.returncode != 0 and "refusing to downgrade" in result.stderr
    # 0006 had nothing to protect and stepped down; 0005 refused.
    assert _alembic("current").stdout.startswith("0005")
    result = _alembic("upgrade", "head")
    assert result.returncode == 0, result.stderr[-2000:]


def test_downgrade_refuses_to_orphan_vectors() -> None:
    _require_config()
    _admin(
        "INSERT INTO embedding_spaces (id, slug, provider, model_id, model_revision, dimension, "
        "encoding_version, collection) "
        "VALUES (md5('z')::uuid, 'z', 'fake', 'm', 'r', 2, 'v1', 'z')",
        "INSERT INTO embedding_jobs (id, document_id, workspace_id, space_id, operation) "
        "VALUES (md5('z')::uuid, md5('z')::uuid, md5('z')::uuid, md5('z')::uuid, 'purge')",
    )
    result = _alembic("downgrade", "0005")
    assert result.returncode != 0 and "refusing to downgrade" in result.stderr
    # 0009, 0008 and 0007 had nothing to protect and stepped down; 0006 refused.
    assert _alembic("current").stdout.startswith("0006")
    result = _alembic("upgrade", "head")
    assert result.returncode == 0, result.stderr[-2000:]


def test_downgrade_and_upgrade_round_trip() -> None:
    _require_config()
    _admin(f"TRUNCATE {TABLES} CASCADE")
    for step in (("downgrade", "base"), ("upgrade", "head")):
        result = _alembic(*step)
        assert result.returncode == 0, result.stderr[-2000:]
    current = _alembic("current")
    assert "0009 (head)" in current.stdout


def test_models_match_migrations() -> None:
    _require_config()
    result = _alembic("check")
    assert result.returncode == 0, result.stderr[-2000:]
    assert "No new upgrade operations detected" in (result.stdout + result.stderr)
