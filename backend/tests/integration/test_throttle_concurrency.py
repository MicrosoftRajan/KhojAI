"""Throttles must hold under concurrency and across API instances (Postgres-backed).

Each limiter serialises check-and-reserve on a transaction-scoped advisory lock and
reserves an attempt row *before* expensive work, so parallel requests cannot all slip
past the check (TOCTOU), and every instance sharing the database sees the same counts.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.integration.conftest import CSRF, PASSWORD, ApiFactory

pytestmark = pytest.mark.integration

WRONG = "definitely not it 99"  # gitleaks:allow (fake test credential)


def _codes(results: list[object]) -> Counter[int]:
    return Counter(r.status_code for r in results)  # type: ignore[attr-defined]


async def _kind_count(engine: AsyncEngine, kind: str) -> int:
    async with engine.connect() as conn:
        return int(
            (
                await conn.execute(
                    text("SELECT count(*) FROM auth_events WHERE kind = :k"), {"k": kind}
                )
            ).scalar_one()
        )


async def test_parallel_wrong_passwords_cannot_exceed_email_limit(
    api_factory: ApiFactory, migrator_engine: AsyncEngine
) -> None:
    api = await api_factory(login_email_max_failures=5)
    await api.register("race.email@example.com")
    # Distinct IPs: only the per-email limit applies.
    results = await asyncio.gather(
        *(
            api.client(f"198.51.100.{i}").post(
                "/api/v1/auth/login",
                json={"email": "race.email@example.com", "password": WRONG},
            )
            for i in range(1, 21)
        )
    )
    assert _codes(results) == Counter({401: 5, 429: 15})
    # Throttled requests are audited but never reserve an attempt (no backoff extension).
    assert await _kind_count(migrator_engine, "login_attempt") == 5
    assert await _kind_count(migrator_engine, "login_throttled") == 15


async def test_parallel_unknown_email_is_throttled_identically(api_factory: ApiFactory) -> None:
    api = await api_factory(login_email_max_failures=3)
    results = await asyncio.gather(
        *(
            api.client(f"198.51.100.{i}").post(
                "/api/v1/auth/login", json={"email": "ghost@example.com", "password": WRONG}
            )
            for i in range(1, 11)
        )
    )
    assert _codes(results) == Counter({401: 3, 429: 7})


async def test_parallel_logins_cannot_exceed_ip_limit(api_factory: ApiFactory) -> None:
    api = await api_factory(login_ip_max_attempts=5)
    results = await asyncio.gather(
        *(
            api.client("198.51.100.77").post(
                "/api/v1/auth/login", json={"email": f"u{i}@example.com", "password": WRONG}
            )
            for i in range(12)
        )
    )
    assert _codes(results) == Counter({401: 5, 429: 7})


async def test_successful_login_resets_email_backoff(api_factory: ApiFactory) -> None:
    api = await api_factory(login_email_max_failures=3)
    await api.register("reset@example.com")
    c = api.client()
    for _ in range(2):
        r = await c.post(
            "/api/v1/auth/login", json={"email": "reset@example.com", "password": WRONG}
        )
        assert r.status_code == 401
    await api.login("reset@example.com")
    for _ in range(2):
        r = await c.post(
            "/api/v1/auth/login", json={"email": "reset@example.com", "password": WRONG}
        )
        assert r.status_code == 401
    # Third failure since the success hits the limit only on the *next* attempt.
    r = await c.post("/api/v1/auth/login", json={"email": "reset@example.com", "password": WRONG})
    assert r.status_code == 401
    r = await c.post(
        "/api/v1/auth/login", json={"email": "reset@example.com", "password": PASSWORD}
    )
    assert r.status_code == 429


async def test_parallel_registrations_cannot_exceed_ip_limit(api_factory: ApiFactory) -> None:
    api = await api_factory(register_ip_max=2)
    results = await asyncio.gather(
        *(
            api.client("198.51.100.88").post(
                "/api/v1/auth/register",
                json={"email": f"reg{i}@example.com", "password": PASSWORD},
            )
            for i in range(10)
        )
    )
    codes = _codes(results)
    assert codes[429] == 8 and codes[201] == 2, codes


async def test_parallel_refreshes_cannot_exceed_ip_limit(api_factory: ApiFactory) -> None:
    api = await api_factory(refresh_ip_per_minute=3)
    headers = {**CSRF, "Cookie": "patramiq_refresh=" + "a" * 43}
    results = await asyncio.gather(
        *(
            api.client("198.51.100.99").post("/api/v1/auth/refresh", headers=headers)
            for _ in range(10)
        )
    )
    assert _codes(results) == Counter({401: 3, 429: 7})


async def test_refresh_limit_is_shared_across_instances(api_factory: ApiFactory) -> None:
    """Two app instances (separate processes in production) share one budget."""
    # Instances share the identifier HMAC key, as production requires (staging/prod
    # refuse to start without it); ephemeral per-process keys would split the buckets.
    shared = {"refresh_ip_per_minute": 3, "identifier_hash_key": "k" * 40}
    first = await api_factory(**shared)
    second = await api_factory(**shared)
    headers = {**CSRF, "Cookie": "patramiq_refresh=" + "a" * 43}
    codes = []
    for api in (first, second, first, second):
        r = await api.client("198.51.100.42").post("/api/v1/auth/refresh", headers=headers)
        codes.append(r.status_code)
    assert codes == [401, 401, 401, 429]
    assert "retry-after" in {k.lower() for k in r.headers}


async def test_parallel_member_adds_cannot_exceed_limit(api_factory: ApiFactory) -> None:
    api = await api_factory(member_add_max_per_hour=3)
    owner = await api.user("adder@example.com")
    path = f"/api/v1/workspaces/{owner.workspace_id}/members"
    results = await asyncio.gather(
        *(
            owner.client.post(
                path, json={"email": f"nobody{i}@example.com", "role": "viewer"}, headers=owner.auth
            )
            for i in range(10)
        )
    )
    assert _codes(results) == Counter({404: 3, 429: 7})


async def test_refresh_expiry_capped_by_session_absolute_expiry(
    api_factory: ApiFactory, migrator_engine: AsyncEngine
) -> None:
    api = await api_factory()
    await api.register("cap@example.com")
    c, _ = await api.login("cap@example.com")
    cookie = c.cookies.get("patramiq_refresh")
    assert cookie
    absolute = datetime.now(UTC) + timedelta(seconds=120)
    async with migrator_engine.begin() as conn:
        await conn.execute(
            text("UPDATE auth_sessions SET absolute_expires_at = :a"), {"a": absolute}
        )

    r = await api.client().post(
        "/api/v1/auth/refresh", headers={**CSRF, "Cookie": f"patramiq_refresh={cookie}"}
    )
    assert r.status_code == 200
    set_cookie = r.headers["set-cookie"]
    max_age = int(set_cookie.split("Max-Age=")[1].split(";")[0])
    assert 0 < max_age <= 120  # not the 7-day refresh TTL
    async with migrator_engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT t.expires_at, s.absolute_expires_at FROM refresh_tokens t "
                    "JOIN auth_sessions s ON s.id = t.session_id WHERE t.used_at IS NULL"
                )
            )
        ).one()
    assert row[0] == row[1]

    # Past the absolute expiry, the (still unexpired-by-TTL) token is refused.
    new_cookie = set_cookie.split("patramiq_refresh=")[1].split(";")[0]
    async with migrator_engine.begin() as conn:
        await conn.execute(
            text("UPDATE auth_sessions SET absolute_expires_at = now() - interval '1 second'")
        )
    r = await api.client().post(
        "/api/v1/auth/refresh", headers={**CSRF, "Cookie": f"patramiq_refresh={new_cookie}"}
    )
    assert r.status_code == 401
