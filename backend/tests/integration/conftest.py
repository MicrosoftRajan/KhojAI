"""Integration fixtures: real Postgres (TLS verify-full) as the least-privilege app role.

Configured by ``scripts/run_integration_tests.sh``. Without configuration the tests are
skipped locally, but fail when ``PATRAMIQ_IT_REQUIRED=1`` (CI) so they never silently
disappear.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.config import Settings
from app.db.migration_settings import MigrationSettings
from app.main import create_app

ORIGIN = "https://app.patramiq.test"
CSRF = {"Origin": ORIGIN, "X-PatramIQ-CSRF": "1"}
PASSWORD = "violet tangerine orbit 42"
TABLES = (
    "embedding_spaces, document_events, documents, auth_events, refresh_tokens, auth_sessions, "
    "workspace_members, workspaces, users"
)


def _env(name: str) -> str | None:
    return os.environ.get(name) or None


def _require_config() -> None:
    missing = [
        n
        for n in (
            "PATRAMIQ_IT_APP_DB_PASSWORD",
            "PATRAMIQ_MIGRATOR_DB_PASSWORD",
            "PATRAMIQ_IT_DB_CA",
        )
        if not _env(n)
    ]
    if missing:
        msg = "integration DB not configured (run scripts/run_integration_tests.sh): " + ", ".join(
            missing
        )
        if _env("PATRAMIQ_IT_REQUIRED"):
            pytest.fail(msg)
        pytest.skip(msg)


def _db_kwargs() -> dict[str, Any]:
    return {
        "db_host": _env("PATRAMIQ_IT_DB_HOST") or "localhost",
        "db_port": int(_env("PATRAMIQ_IT_DB_PORT") or 55432),
        "db_name": _env("PATRAMIQ_IT_DB_NAME") or "patramiq_test",
        "db_ssl_mode": "verify-full",
        "db_ssl_root_cert": Path(_env("PATRAMIQ_IT_DB_CA") or ""),
    }


def make_it_settings(**overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "env": "test",
        **_db_kwargs(),
        "db_user": "patramiq_app",
        "db_password": _env("PATRAMIQ_IT_APP_DB_PASSWORD") or "",
        "trusted_hosts": ["testserver"],
        "cors_allowed_origins": [ORIGIN],
        "qdrant_url": "http://127.0.0.1:1",
        "argon2_memory_kib": 8192,
        "argon2_time_cost": 1,
        # Generous limits by default; throttle tests override them.
        "register_ip_max": 1000,
        "login_ip_max_attempts": 1000,
        "refresh_ip_per_minute": 1000,
        # Host tests have no probe container; the real one is covered by tests/sandbox.
        "pdf_probe_mode": "subprocess",
    }
    base.update(overrides)
    return Settings(**base)


@pytest.fixture
async def migrator_engine() -> AsyncIterator[AsyncEngine]:
    _require_config()
    engine = MigrationSettings(**_db_kwargs()).create_engine()
    async with engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE {TABLES} CASCADE"))
    try:
        yield engine
    finally:
        await engine.dispose()


@dataclass
class Api:
    """Test harness: one app (lifespan running), one cookie jar per simulated user."""

    app: FastAPI
    clients: list[httpx.AsyncClient] = field(default_factory=list)

    def client(self, ip: str = "203.0.113.10") -> httpx.AsyncClient:
        c = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app, client=(ip, 40000)),
            base_url="https://testserver",
        )
        self.clients.append(c)
        return c

    async def register(
        self, email: str, password: str = PASSWORD, ip: str = "203.0.113.10"
    ) -> dict[str, Any]:
        r = await self.client(ip).post(
            "/api/v1/auth/register", json={"email": email, "password": password}
        )
        assert r.status_code == 201, r.text
        return r.json()  # type: ignore[no-any-return]

    async def login(
        self, email: str, password: str = PASSWORD, ip: str = "203.0.113.10"
    ) -> tuple[httpx.AsyncClient, str]:
        c = self.client(ip)
        r = await c.post("/api/v1/auth/login", json={"email": email, "password": password})
        assert r.status_code == 200, r.text
        return c, r.json()["access_token"]

    async def user(self, email: str) -> User:
        reg = await self.register(email)
        client, token = await self.login(email)
        return User(
            email=email,
            id=reg["user"]["id"],
            workspace_id=reg["workspace"]["id"],
            client=client,
            token=token,
        )


@dataclass
class User:
    email: str
    id: str
    workspace_id: str
    client: httpx.AsyncClient
    token: str

    @property
    def auth(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}


ApiFactory = Callable[..., Awaitable[Api]]


@pytest.fixture
def storage_root(tmp_path: Path) -> Path:
    """Private storage root for this test (shared by every app instance in the test)."""
    return tmp_path / "store"


@pytest.fixture
async def api_factory(
    migrator_engine: AsyncEngine, storage_root: Path
) -> AsyncIterator[ApiFactory]:
    stack: list[tuple[Api, Any]] = []

    async def _make(**overrides: Any) -> Api:
        overrides.setdefault("storage_local_root", storage_root)
        app = create_app(make_it_settings(**overrides))
        lifespan = app.router.lifespan_context(app)
        await lifespan.__aenter__()
        api = Api(app=app)
        stack.append((api, lifespan))
        return api

    yield _make
    for api, lifespan in reversed(stack):
        for c in api.clients:
            await c.aclose()
        await lifespan.__aexit__(None, None, None)


@pytest.fixture
async def api(api_factory: ApiFactory) -> Api:
    return await api_factory()
