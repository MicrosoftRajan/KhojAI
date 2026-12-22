"""Integration tests against the running docker compose stack.

Run: docker compose -f infrastructure/docker-compose.yml up -d --build --wait
     PATRAMIQ_IT_BASE_URL=http://127.0.0.1:8000 uv run pytest -m integration
"""

from __future__ import annotations

import os

import httpx
import pytest

pytestmark = pytest.mark.integration

BASE_URL = os.environ.get("PATRAMIQ_IT_BASE_URL", "http://127.0.0.1:8000")


def test_ready_with_tls_postgres_and_authenticated_qdrant() -> None:
    r = httpx.get(f"{BASE_URL}/api/v1/health/ready", timeout=10)
    assert r.status_code == 200, r.text
    assert r.json() == {"status": "ready", "components": {"database": "ok", "qdrant": "ok"}}


def test_security_headers_on_real_server() -> None:
    r = httpx.get(f"{BASE_URL}/api/v1/health", timeout=5)
    assert r.headers["x-content-type-options"] == "nosniff"
    assert "server" not in r.headers  # --no-server-header


def test_untrusted_host_rejected_on_real_server() -> None:
    r = httpx.get(f"{BASE_URL}/api/v1/health", headers={"Host": "evil.example"}, timeout=5)
    assert r.status_code == 400
