"""Auth tables: sessions, refresh tokens, append-only events. No RLS (pre-identity)."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AuthEvent, AuthSession, RefreshToken, User


async def record_event(
    session: AsyncSession,
    kind: str,
    *,
    user_id: uuid.UUID | None = None,
    email_hmac: bytes | None = None,
    ip_hmac: bytes | None = None,
) -> None:
    # clock_timestamp(), not now(): now() is the transaction start, which would misorder
    # rows written by transactions that waited on a throttle lock.
    await session.execute(
        insert(AuthEvent).values(
            id=uuid.uuid4(),
            kind=kind,
            user_id=user_id,
            email_hmac=email_hmac,
            ip_hmac=ip_hmac,
            created_at=func.clock_timestamp(),
        )
    )


async def count_events_by_ip(
    session: AsyncSession, ip_hmac: bytes, kinds: Sequence[str], since: datetime
) -> tuple[int, datetime | None]:
    row = (
        await session.execute(
            select(func.count(), func.min(AuthEvent.created_at)).where(
                AuthEvent.ip_hmac == ip_hmac,
                AuthEvent.kind.in_(kinds),
                AuthEvent.created_at > since,
            )
        )
    ).one()
    return int(row[0]), row[1]


async def email_attempts_since_last_success(
    session: AsyncSession, email_hmac: bytes, since: datetime
) -> tuple[int, datetime | None]:
    last_ok = (
        select(func.max(AuthEvent.created_at))
        .where(AuthEvent.email_hmac == email_hmac, AuthEvent.kind == "login_ok")
        .scalar_subquery()
    )
    lower = func.greatest(since, func.coalesce(last_ok, since))
    row = (
        await session.execute(
            select(func.count(), func.max(AuthEvent.created_at)).where(
                AuthEvent.email_hmac == email_hmac,
                AuthEvent.kind == "login_attempt",
                AuthEvent.created_at > lower,
            )
        )
    ).one()
    return int(row[0]), row[1]


async def count_user_events(
    session: AsyncSession, user_id: uuid.UUID, kind: str, since: datetime
) -> tuple[int, datetime | None]:
    row = (
        await session.execute(
            select(func.count(), func.min(AuthEvent.created_at)).where(
                AuthEvent.user_id == user_id,
                AuthEvent.kind == kind,
                AuthEvent.created_at > since,
            )
        )
    ).one()
    return int(row[0]), row[1]


async def create_session(
    session: AsyncSession, user_id: uuid.UUID, absolute_expires_at: datetime
) -> AuthSession:
    auth_session = AuthSession(user_id=user_id, absolute_expires_at=absolute_expires_at)
    session.add(auth_session)
    await session.flush()
    return auth_session


async def add_refresh_token(
    session: AsyncSession, session_id: uuid.UUID, token_hash: bytes, expires_at: datetime
) -> None:
    session.add(RefreshToken(session_id=session_id, token_hash=token_hash, expires_at=expires_at))
    await session.flush()


async def lock_refresh_token(
    session: AsyncSession, token_hash: bytes
) -> tuple[RefreshToken, AuthSession] | None:
    """Row-lock the token and its session: concurrent refreshes serialise here."""
    row = (
        await session.execute(
            select(RefreshToken, AuthSession)
            .join(AuthSession, AuthSession.id == RefreshToken.session_id)
            .where(RefreshToken.token_hash == token_hash)
            .with_for_update()
        )
    ).first()
    return (row[0], row[1]) if row else None


async def revoke_session(
    session: AsyncSession, session_id: uuid.UUID, reason: str, now: datetime
) -> None:
    await session.execute(
        update(AuthSession)
        .where(AuthSession.id == session_id, AuthSession.revoked_at.is_(None))
        .values(revoked_at=now, revoke_reason=reason)
    )


async def load_active_principal(
    session: AsyncSession, session_id: uuid.UUID, user_id: uuid.UUID, now: datetime
) -> bool:
    """True if the session is live and the user is active (checked on every request)."""
    found = (
        await session.execute(
            select(AuthSession.id)
            .join(User, User.id == AuthSession.user_id)
            .where(
                AuthSession.id == session_id,
                AuthSession.user_id == user_id,
                AuthSession.revoked_at.is_(None),
                AuthSession.absolute_expires_at > now,
                User.is_active.is_(True),
            )
        )
    ).first()
    return found is not None
