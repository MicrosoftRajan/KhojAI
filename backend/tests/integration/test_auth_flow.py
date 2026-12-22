"""Authentication flows and their security controls against real Postgres."""

from __future__ import annotations

import asyncio
import json
import logging

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.integration.conftest import CSRF, PASSWORD, Api, ApiFactory

# Fake inputs for negative tests, not secrets.
WRONG_PASSWORD = "wrong-pass-123"  # gitleaks:allow
COMMON_PASSWORD = "q1w2e3r4t5y6"  # gitleaks:allow (on the common-password denylist)


pytestmark = pytest.mark.integration


def _with_cookie(value: str) -> dict[str, str]:
    """Explicit Cookie header: the cookie jar would not send hand-set cookies for the
    dotless test host, which would make replay tests pass vacuously."""
    return {**CSRF, "Cookie": f"patramiq_refresh={value}"}


def _body_without_request_id(r: object) -> dict[str, object]:
    body = json.loads(r.text)  # type: ignore[attr-defined]
    body["error"].pop("request_id", None)
    return body  # type: ignore[no-any-return]


# --- Registration ---------------------------------------------------------------------


async def test_register_creates_user_and_owned_workspace(api: Api) -> None:
    body = await api.register("Alice@Example.com")
    assert body["user"]["email"] == "alice@example.com"
    assert body["workspace"]["role"] == "owner"
    assert "password" not in json.dumps(body) and "hash" not in json.dumps(body)


async def test_register_duplicate_email_case_insensitive(api: Api) -> None:
    await api.register("bob@example.com")
    r = await api.client().post(
        "/api/v1/auth/register", json={"email": "BOB@example.com", "password": PASSWORD}
    )
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "email_unavailable"


@pytest.mark.parametrize(
    "payload",
    [
        {"email": "c@example.com", "password": "short"},
        {"email": "c@example.com", "password": COMMON_PASSWORD},
        {"email": "not-an-email", "password": PASSWORD},
        {"email": "c@example.com", "password": PASSWORD, "is_active": False},
        {"email": "c@example.com", "password": PASSWORD, "role": "owner"},
    ],
)
async def test_register_rejects_invalid_input_and_mass_assignment(
    api: Api, payload: dict[str, object]
) -> None:
    r = await api.client().post("/api/v1/auth/register", json=payload)
    assert r.status_code == 422


async def test_register_throttled_per_ip(api_factory: ApiFactory) -> None:
    api = await api_factory(register_ip_max=3)
    for i in range(3):
        await api.register(f"u{i}@example.com", ip="198.51.100.7")
    r = await api.client("198.51.100.7").post(
        "/api/v1/auth/register", json={"email": "u9@example.com", "password": PASSWORD}
    )
    assert r.status_code == 429 and int(r.headers["retry-after"]) > 0
    other = await api.client("198.51.100.8").post(
        "/api/v1/auth/register", json={"email": "u9@example.com", "password": PASSWORD}
    )
    assert other.status_code == 201


# --- Login -------------------------------------------------------------------------------


async def test_login_sets_hardened_refresh_cookie(api: Api) -> None:
    await api.register("dana@example.com")
    r = await api.client().post(
        "/api/v1/auth/login", json={"email": "dana@example.com", "password": PASSWORD}
    )
    assert r.status_code == 200
    body = r.json()
    assert body["token_type"] == "bearer" and body["expires_in"] == 600
    cookie = r.headers["set-cookie"]
    for attr in ("patramiq_refresh=", "HttpOnly", "Secure", "SameSite=strict", "Path=/api/v1/auth"):
        assert attr.lower() in cookie.lower(), attr
    assert body["access_token"] not in cookie


async def test_unknown_email_and_wrong_password_are_indistinguishable(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    await api.register("quinn@example.com")
    hasher = api.app.state.auth_service._hasher
    calls = {"verify": 0}
    original = hasher.verify

    async def counting(h: str, p: str) -> bool:
        calls["verify"] += 1
        return await original(h, p)

    monkeypatch.setattr(hasher, "verify", counting)
    c = api.client()
    wrong = await c.post(
        "/api/v1/auth/login", json={"email": "quinn@example.com", "password": "x" * 14}
    )
    assert calls["verify"] == 1
    unknown = await c.post(
        "/api/v1/auth/login", json={"email": "nobody@example.com", "password": "x" * 14}
    )
    assert calls["verify"] == 2  # dummy hash verified: same Argon2 cost on both paths
    assert wrong.status_code == unknown.status_code == 401
    assert _body_without_request_id(wrong) == _body_without_request_id(unknown)
    assert wrong.headers["www-authenticate"] == "Bearer"


async def test_login_email_throttle_with_backoff_including_unknown_email(
    api_factory: ApiFactory,
) -> None:
    api = await api_factory(login_email_max_failures=3)
    await api.register("frank@example.com")
    for email in ("frank@example.com", "ghost@example.com"):
        c = api.client()
        for _ in range(3):
            r = await c.post(
                "/api/v1/auth/login",
                json={
                    "email": email,
                    "password": WRONG_PASSWORD,
                },
            )
            assert r.status_code == 401
        r = await c.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
        assert r.status_code == 429, email  # even the correct password is blocked
        assert 0 < int(r.headers["retry-after"]) <= 60


async def test_login_ip_throttle(api_factory: ApiFactory) -> None:
    api = await api_factory(login_ip_max_attempts=4)
    c = api.client("192.0.2.50")
    for i in range(4):
        await c.post(
            "/api/v1/auth/login", json={"email": f"x{i}@example.com", "password": "wrong-pass-1"}
        )
    r = await c.post(
        "/api/v1/auth/login", json={"email": "y@example.com", "password": "wrong-pass-1"}
    )
    assert r.status_code == 429


async def test_x_forwarded_for_cannot_evade_ip_throttle(api_factory: ApiFactory) -> None:
    api = await api_factory(login_ip_max_attempts=3)
    c = api.client("192.0.2.60")
    for i in range(3):
        await c.post(
            "/api/v1/auth/login",
            json={"email": f"z{i}@example.com", "password": "wrong-pass-1"},
            headers={"X-Forwarded-For": f"10.0.0.{i}"},
        )
    r = await c.post(
        "/api/v1/auth/login",
        json={"email": "z9@example.com", "password": "wrong-pass-1"},
        headers={"X-Forwarded-For": "10.9.9.9"},
    )
    assert r.status_code == 429


async def test_inactive_user_cannot_login(api: Api, migrator_engine: AsyncEngine) -> None:
    await api.register("gina@example.com")
    async with migrator_engine.begin() as conn:
        await conn.execute(text("UPDATE users SET is_active = false"))
    r = await api.client().post(
        "/api/v1/auth/login", json={"email": "gina@example.com", "password": PASSWORD}
    )
    assert r.status_code == 401 and r.json()["error"]["code"] == "invalid_credentials"


# --- Refresh rotation / reuse detection ------------------------------------------------------


async def test_refresh_rotates_and_reuse_revokes_whole_session(api: Api) -> None:
    await api.register("hank@example.com")
    c, access1 = await api.login("hank@example.com")
    old_cookie = c.cookies.get("patramiq_refresh")

    r = await c.post("/api/v1/auth/refresh", headers=CSRF)
    assert r.status_code == 200
    new_cookie = c.cookies.get("patramiq_refresh")
    assert new_cookie and new_cookie != old_cookie
    access2 = r.json()["access_token"]

    # Attacker replays the stolen, already-rotated token.
    assert old_cookie
    attacker = api.client("198.51.100.99")
    r = await attacker.post("/api/v1/auth/refresh", headers=_with_cookie(old_cookie))
    assert r.status_code == 401

    # The whole family is revoked: legitimate refresh and both access tokens are dead.
    assert (await c.post("/api/v1/auth/refresh", headers=CSRF)).status_code == 401
    for token in (access1, access2):
        r = await c.get("/api/v1/workspaces", headers={"Authorization": f"Bearer {token}"})
        assert r.status_code == 401


async def test_concurrent_refresh_with_same_token(api: Api) -> None:
    await api.register("ivy@example.com")
    c, _ = await api.login("ivy@example.com")
    cookie = c.cookies.get("patramiq_refresh")
    assert cookie
    clients = [api.client(), api.client()]
    results = await asyncio.gather(
        *(cl.post("/api/v1/auth/refresh", headers=_with_cookie(cookie)) for cl in clients)
    )
    codes = sorted(r.status_code for r in results)
    assert codes == [200, 401]
    winner = next(r for r in results if r.status_code == 200)
    # Second use was treated as reuse: the session (and the winner's new token) is revoked.
    r = await c.get(
        "/api/v1/workspaces", headers={"Authorization": f"Bearer {winner.json()['access_token']}"}
    )
    assert r.status_code == 401


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"X-PatramIQ-CSRF": "1"},  # no Origin
        {"Origin": "https://evil.example", "X-PatramIQ-CSRF": "1"},
        {"Origin": "https://app.patramiq.test"},  # no custom header
        {"Origin": "https://app.patramiq.test", "X-PatramIQ-CSRF": "0"},
    ],
)
async def test_refresh_and_logout_require_origin_and_csrf_header(
    api: Api, headers: dict[str, str]
) -> None:
    await api.register("jack@example.com")
    c, _ = await api.login("jack@example.com")
    for path in ("/api/v1/auth/refresh", "/api/v1/auth/logout"):
        r = await c.post(path, headers=headers)
        assert r.status_code == 403 and r.json()["error"]["code"] == "csrf_failed"


async def test_refresh_without_cookie_or_with_garbage(api: Api) -> None:
    c = api.client()
    assert (await c.post("/api/v1/auth/refresh", headers=CSRF)).status_code == 401
    r = await c.post("/api/v1/auth/refresh", headers=_with_cookie("garbage"))
    assert r.status_code == 401
    r = await c.post("/api/v1/auth/refresh", headers=_with_cookie("a" * 43))  # well-formed, unknown
    assert r.status_code == 401


# --- Logout -------------------------------------------------------------------------------------


async def test_logout_kills_access_and_refresh(api: Api) -> None:
    await api.register("kate@example.com")
    c, access = await api.login("kate@example.com")
    auth = {"Authorization": f"Bearer {access}"}
    assert (await c.get("/api/v1/workspaces", headers=auth)).status_code == 200
    r = await c.post("/api/v1/auth/logout", headers=CSRF)
    assert r.status_code == 204
    assert "max-age=0" in r.headers["set-cookie"].lower()
    assert (await c.get("/api/v1/workspaces", headers=auth)).status_code == 401


async def test_logout_is_idempotent(api: Api) -> None:
    c = api.client()
    assert (await c.post("/api/v1/auth/logout", headers=_with_cookie("a" * 43))).status_code == 204
    assert (await c.post("/api/v1/auth/logout", headers=_with_cookie("garbage"))).status_code == 204
    assert (await api.client().post("/api/v1/auth/logout", headers=CSRF)).status_code == 204


# --- Audit / logging ------------------------------------------------------------------------------


async def test_auth_events_are_pseudonymised(api: Api, migrator_engine: AsyncEngine) -> None:
    await api.register("leo@example.com")
    await api.login("leo@example.com")
    async with migrator_engine.connect() as conn:
        rows = (await conn.execute(text("SELECT kind, email_hmac, ip_hmac FROM auth_events"))).all()
    kinds = {r[0] for r in rows}
    assert {"register", "login_ok"} <= kinds
    for _, email_hmac, ip_hmac in rows:
        for value in (email_hmac, ip_hmac):
            assert value is None or (len(value) == 32 and b"leo" not in value)


async def test_auth_logs_contain_no_email_password_or_tokens(
    api: Api, caplog: pytest.LogCaptureFixture
) -> None:
    from app.core.logging import JsonFormatter

    caplog.set_level(logging.DEBUG)
    await api.register("mia@example.com")
    c, access = await api.login("mia@example.com")
    await c.post(
        "/api/v1/auth/login",
        json={
            "email": "mia@example.com",
            "password": WRONG_PASSWORD,
        },
    )
    refresh = c.cookies.get("patramiq_refresh") or ""
    formatted = "\n".join(JsonFormatter().format(rec) for rec in caplog.records)
    for secret in (
        "mia@example.com",
        PASSWORD,
        WRONG_PASSWORD,
        access,
        refresh,
    ):
        assert secret and secret not in formatted
