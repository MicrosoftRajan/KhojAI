"""Migration round-trip and model/migration drift. Named test_zz_* so it runs after the
other integration modules; it leaves the database at head."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.integration.conftest import _require_config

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


def test_downgrade_and_upgrade_round_trip() -> None:
    _require_config()
    for step in (("downgrade", "base"), ("upgrade", "head")):
        result = _alembic(*step)
        assert result.returncode == 0, result.stderr[-2000:]
    current = _alembic("current")
    assert "0004 (head)" in current.stdout


def test_models_match_migrations() -> None:
    _require_config()
    result = _alembic("check")
    assert result.returncode == 0, result.stderr[-2000:]
    assert "No new upgrade operations detected" in (result.stdout + result.stderr)
