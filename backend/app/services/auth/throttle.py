"""Postgres-backed, concurrency-safe brute-force protection.

Every limiter follows one pattern, in a single short transaction, *before* any expensive
or side-effecting work (Argon2, user lookup, token checks):

1. ``pg_advisory_xact_lock(namespace, key)``: serialises check-and-reserve for the same
   subject across all API instances (key = first 4 bytes of an HMAC pseudonym or UUID; a
   collision only adds serialisation, it can never bypass a limit). Locks are taken in
   ascending namespace order, so they cannot deadlock, and are released at commit.
2. Count the subject's attempts in the window (indexed ``auth_events`` queries).
3. Over the limit: write a ``*_throttled`` audit row (not counted, so hammering cannot
   extend a victim's backoff) and raise 429 with ``Retry-After``.
   Otherwise: write an ``*_attempt`` row (pessimistic: counts whether or not the request
   later succeeds).

Per-email login limits apply equally to unknown emails (no enumeration) and use
exponential backoff, never a permanent lockout.
"""

from __future__ import annotations

import math
import uuid
from datetime import UTC, datetime, timedelta
from enum import IntEnum

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.core.exceptions import RateLimitedError
from app.db.repositories import auth as auth_repo
from app.db.tenancy import tenant_transaction

BACKOFF_BASE_S = 60
REFRESH_WINDOW_S = 60
MEMBER_ADD_WINDOW_S = 3600


class LockNamespace(IntEnum):
    """Advisory-lock namespaces; numeric order is the global lock order."""

    LOGIN_EMAIL = 1
    LOGIN_IP = 2
    REGISTER_IP = 3
    REFRESH_IP = 4
    MEMBER_ADD = 5
    UPLOAD_USER = 6
    PROCESS_USER = 7
    PROCESS_WORKSPACE = 8
    INDEX_USER = 9
    ASK_USER = 10  # this and the next one: taken in app_reserve_ask (migration 0009)
    ASK_WORKSPACE = 11


# ---------------------------------------------------------------- pure helpers --------


def email_backoff_remaining(
    failures: int,
    last_failure_at: datetime | None,
    now: datetime,
    max_failures: int,
    backoff_max_s: int,
) -> int | None:
    """Seconds the caller must wait, or None. Backoff doubles per failure past the limit."""
    if failures < max_failures or last_failure_at is None:
        return None
    exponent = min(failures - max_failures, 16)
    delay = min(BACKOFF_BASE_S * (2**exponent), backoff_max_s)
    remaining = (last_failure_at + timedelta(seconds=delay) - now).total_seconds()
    return math.ceil(remaining) if remaining > 0 else None


def window_remaining(oldest_in_window: datetime | None, window_s: int, now: datetime) -> int:
    if oldest_in_window is None:
        return window_s
    remaining = (oldest_in_window + timedelta(seconds=window_s) - now).total_seconds()
    return max(1, math.ceil(remaining))


def lock_key(subject: bytes) -> int:
    """Signed int4 derived from a pseudonym/UUID (advisory locks take (int4, int4))."""
    return int.from_bytes(subject[:4], "big", signed=True)


async def lock(session: AsyncSession, namespace: LockNamespace, subject: bytes) -> None:
    await session.execute(select(func.pg_advisory_xact_lock(int(namespace), lock_key(subject))))


async def db_now(session: AsyncSession) -> datetime:
    """Wall clock from the database (same clock as event timestamps)."""
    value: datetime = (await session.execute(select(func.clock_timestamp()))).scalar_one()
    return value.astimezone(UTC)


# ---------------------------------------------------------------- reservations --------


async def reserve_login(
    session: AsyncSession,
    settings: Settings,
    *,
    email_hmac: bytes | None,
    ip_hmac: bytes,
) -> None:
    """Reserve one login attempt or raise RateLimitedError (``email_hmac`` None when the
    submitted email was not even valid: only the IP limit applies)."""
    retry: int | None = None
    async with tenant_transaction(session, None):
        if email_hmac is not None:
            await lock(session, LockNamespace.LOGIN_EMAIL, email_hmac)
        await lock(session, LockNamespace.LOGIN_IP, ip_hmac)
        now = await db_now(session)

        ip_count, ip_oldest = await auth_repo.count_events_by_ip(
            session,
            ip_hmac,
            ("login_attempt",),
            now - timedelta(seconds=settings.login_ip_window_s),
        )
        if ip_count >= settings.login_ip_max_attempts:
            retry = window_remaining(ip_oldest, settings.login_ip_window_s, now)
        elif email_hmac is not None:
            attempts, last = await auth_repo.email_attempts_since_last_success(
                session, email_hmac, now - timedelta(seconds=settings.login_email_window_s)
            )
            retry = email_backoff_remaining(
                attempts,
                last,
                now,
                settings.login_email_max_failures,
                settings.login_backoff_max_s,
            )

        kind = "login_throttled" if retry is not None else "login_attempt"
        await auth_repo.record_event(session, kind, email_hmac=email_hmac, ip_hmac=ip_hmac)
    if retry is not None:
        raise RateLimitedError(retry)


async def _reserve_ip_window(
    session: AsyncSession,
    namespace: LockNamespace,
    ip_hmac: bytes,
    *,
    attempt_kind: str,
    throttled_kind: str,
    limit: int,
    window_s: int,
) -> None:
    retry: int | None = None
    async with tenant_transaction(session, None):
        await lock(session, namespace, ip_hmac)
        now = await db_now(session)
        count, oldest = await auth_repo.count_events_by_ip(
            session, ip_hmac, (attempt_kind,), now - timedelta(seconds=window_s)
        )
        if count >= limit:
            retry = window_remaining(oldest, window_s, now)
        kind = throttled_kind if retry is not None else attempt_kind
        await auth_repo.record_event(session, kind, ip_hmac=ip_hmac)
    if retry is not None:
        raise RateLimitedError(retry)


async def reserve_register(session: AsyncSession, settings: Settings, ip_hmac: bytes) -> None:
    await _reserve_ip_window(
        session,
        LockNamespace.REGISTER_IP,
        ip_hmac,
        attempt_kind="register_attempt",
        throttled_kind="register_throttled",
        limit=settings.register_ip_max,
        window_s=settings.register_ip_window_s,
    )


async def reserve_refresh(session: AsyncSession, settings: Settings, ip_hmac: bytes) -> None:
    await _reserve_ip_window(
        session,
        LockNamespace.REFRESH_IP,
        ip_hmac,
        attempt_kind="refresh_attempt",
        throttled_kind="refresh_throttled",
        limit=settings.refresh_ip_per_minute,
        window_s=REFRESH_WINDOW_S,
    )


async def reserve_member_add(
    session: AsyncSession, settings: Settings, actor_id: uuid.UUID
) -> None:
    retry: int | None = None
    async with tenant_transaction(session, None):
        await lock(session, LockNamespace.MEMBER_ADD, actor_id.bytes)
        now = await db_now(session)
        count, oldest = await auth_repo.count_user_events(
            session, actor_id, "member_add", now - timedelta(seconds=MEMBER_ADD_WINDOW_S)
        )
        if count >= settings.member_add_max_per_hour:
            retry = window_remaining(oldest, MEMBER_ADD_WINDOW_S, now)
        kind = "member_add_throttled" if retry is not None else "member_add"
        await auth_repo.record_event(session, kind, user_id=actor_id)
    if retry is not None:
        raise RateLimitedError(retry)
