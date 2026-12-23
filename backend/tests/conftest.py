from __future__ import annotations

import tempfile
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict

from app.config import Settings
from app.main import create_app

# Private (0700) per-session storage root for apps started in unit tests.
_UNIT_STORAGE = Path(tempfile.mkdtemp(prefix="patramiq-unit-storage-"))


def make_settings(**overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "env": "test",
        "trusted_hosts": ["testserver", "localhost"],
        "db_ssl_mode": "disable",
        # Unroutable ports: probes fail fast and deterministically without Docker.
        "db_host": "127.0.0.1",
        "db_port": 1,
        "qdrant_url": "http://127.0.0.1:1",
        "readiness_timeout_s": 2.0,
        "max_request_body_bytes": 1024,
        # Cheap Argon2 for test speed; production uses the OWASP profile defaults.
        "argon2_memory_kib": 8192,
        "argon2_time_cost": 1,
        "storage_local_root": _UNIT_STORAGE / "store",
        # Host tests have no probe container; the real one is covered by tests/sandbox.
        "pdf_probe_mode": "subprocess",
    }
    base.update(overrides)
    return Settings(**base)


class _StrictBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str


def _add_test_routes(app: FastAPI) -> None:
    @app.post("/_test/echo-size")
    async def echo_size(request: Request) -> dict[str, int]:
        return {"size": len(await request.body())}

    @app.post("/_test/strict")
    async def strict(body: _StrictBody) -> dict[str, str]:
        return {"name": body.name}

    @app.get("/_test/boom")
    async def boom() -> None:
        raise RuntimeError("secret internal detail: postgresql://user:pw@db/x")


@pytest.fixture
def app_factory() -> Callable[..., FastAPI]:
    def _factory(**overrides: Any) -> FastAPI:
        app = create_app(make_settings(**overrides))
        _add_test_routes(app)
        return app

    return _factory


@pytest.fixture
def client(app_factory: Callable[..., FastAPI]) -> Iterator[TestClient]:
    with TestClient(app_factory(), raise_server_exceptions=False) as c:
        yield c
