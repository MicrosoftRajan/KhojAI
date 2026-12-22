"""Password hashing, credential policy, throttle math, rate limiter, client-IP keys,
role ranks."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import anyio
import pytest

from app.config import Settings
from app.core.client_ip import hmac_identifier, throttle_key
from app.db.models import WorkspaceRole
from app.services.auth.credentials import (
    InvalidEmailError,
    PasswordPolicyError,
    check_password_policy,
    normalize_email,
)
from app.services.auth.password import PasswordHasher
from app.services.auth.throttle import (
    LockNamespace,
    email_backoff_remaining,
    lock_key,
    window_remaining,
)

FAST = {"env": "test", "argon2_memory_kib": 8192, "argon2_time_cost": 1}


# --- Argon2id -------------------------------------------------------------------------


async def test_hash_is_argon2id_and_verifies() -> None:
    h = PasswordHasher(Settings(**FAST))
    digest = await h.hash("correct horse battery staple")
    assert digest.startswith("$argon2id$")
    assert await h.verify(digest, "correct horse battery staple")
    assert not await h.verify(digest, "wrong password here")


async def test_invalid_hash_fails_closed() -> None:
    h = PasswordHasher(Settings(**FAST))
    assert not await h.verify("not-a-hash", "anything")


async def test_rehash_needed_when_parameters_change() -> None:
    weak = PasswordHasher(Settings(**FAST))
    digest = await weak.hash("correct horse battery staple")
    strong = PasswordHasher(Settings(env="test", argon2_memory_kib=16384, argon2_time_cost=2))
    assert strong.needs_rehash(digest)
    assert not weak.needs_rehash(digest)


async def test_hash_concurrency_is_bounded() -> None:
    h = PasswordHasher(Settings(**FAST, password_hash_concurrency=2))
    inner = h._hasher
    state = {"active": 0, "peak": 0}

    class TrackingHasher:
        def hash(self, pw: str) -> str:
            state["active"] += 1
            state["peak"] = max(state["peak"], state["active"])
            try:
                return inner.hash(pw)
            finally:
                state["active"] -= 1

    h._hasher = TrackingHasher()  # type: ignore[assignment]
    async with anyio.create_task_group() as tg:
        for _ in range(8):
            tg.start_soon(h.hash, "correct horse battery staple")
    assert 1 <= state["peak"] <= 2


# --- Email normalisation / password policy -----------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Alice@Example.COM", "alice@example.com"),
        ("  bob@example.com ", "bob@example.com"),
        ("\uff43\uff41\uff52\uff4f\uff4c@example.com", "carol@example.com"),  # fullwidth -> NFKC
    ],
)
def test_email_normalization(raw: str, expected: str) -> None:
    assert normalize_email(raw) == expected


@pytest.mark.parametrize(
    "bad", ["", "no-at-sign", "a@", "@b.com", "a b@c.com", "x" * 250 + "@e.com"]
)
def test_invalid_email_rejected(bad: str) -> None:
    with pytest.raises(InvalidEmailError):
        normalize_email(bad)


@pytest.mark.parametrize(
    "password",
    [
        "short",  # too short
        "x" * 129,  # too long
        "q1w2e3r4t5y6",  # common list
        "aaaaaaaaaaaaaaa",  # trivial
        "123456789012",  # sequential
        "my-alice1-secret",  # contains email local part
    ],
)
def test_password_policy_rejects(password: str) -> None:
    with pytest.raises(PasswordPolicyError):
        check_password_policy(password, "alice1@example.com")


def test_password_policy_accepts_reasonable_passphrase() -> None:
    check_password_policy("violet tangerine orbit 42", "alice1@example.com")


# --- Throttle math --------------------------------------------------------------------------

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


def test_no_backoff_below_limit() -> None:
    assert email_backoff_remaining(4, NOW, NOW, 5, 900) is None


@pytest.mark.parametrize(("failures", "expected"), [(5, 60), (6, 120), (7, 240), (20, 900)])
def test_backoff_doubles_and_caps(failures: int, expected: int) -> None:
    assert email_backoff_remaining(failures, NOW, NOW, 5, 900) == expected


def test_backoff_expires() -> None:
    later = NOW + timedelta(seconds=61)
    assert email_backoff_remaining(5, NOW, later, 5, 900) is None


def test_window_remaining() -> None:
    assert window_remaining(NOW - timedelta(seconds=100), 900, NOW) == 800
    assert window_remaining(None, 900, NOW) == 900


# --- In-memory limiter ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("subject", "expected"),
    [(b"\x00\x00\x00\x01rest", 1), (b"\xff\xff\xff\xffrest", -1), (b"\x7f\xff\xff\xff", 2**31 - 1)],
)
def test_lock_key_is_signed_int4_from_prefix(subject: bytes, expected: int) -> None:
    assert lock_key(subject) == expected


def test_lock_namespaces_are_unique_and_ordered() -> None:
    values = [ns.value for ns in LockNamespace]
    assert values == sorted(values) and len(set(values)) == len(values)


def test_ipv6_bucketed_by_64() -> None:
    assert throttle_key("2001:db8::1") == throttle_key("2001:db8::ffff:1")
    assert throttle_key("2001:db8:0:1::1") != throttle_key("2001:db8::1")


def test_ipv4_and_mapped_ipv4_equal() -> None:
    assert throttle_key("::ffff:203.0.113.7") == throttle_key("203.0.113.7") == "203.0.113.7"


def test_hmac_identifier_domain_separated() -> None:
    key = b"k" * 32
    assert hmac_identifier(key, "email", "x") != hmac_identifier(key, "ip", "x")
    assert hmac_identifier(key, "ip", "x") == hmac_identifier(key, "ip", "x")


# --- Roles -------------------------------------------------------------------------------------


def test_role_ranking() -> None:
    assert WorkspaceRole.OWNER.at_least(WorkspaceRole.EDITOR)
    assert WorkspaceRole.EDITOR.at_least(WorkspaceRole.VIEWER)
    assert not WorkspaceRole.VIEWER.at_least(WorkspaceRole.EDITOR)
    assert not WorkspaceRole.EDITOR.at_least(WorkspaceRole.OWNER)
