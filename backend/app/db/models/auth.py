from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, LargeBinary, String
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, created_at_col, uuid_pk

AUTH_EVENT_KINDS = (
    "register",
    "login_ok",
    "login_fail",
    "login_throttled",
    "refresh_ok",
    "refresh_reuse",
    "logout",
    "member_add",
    # 0002: attempts are reserved before expensive work (atomic throttling).
    "login_attempt",
    "register_attempt",
    "refresh_attempt",
    "refresh_throttled",
    "register_throttled",
    "member_add_throttled",
)
REVOKE_REASONS = ("logout", "reuse_detected", "expired", "admin")


class AuthSession(Base):
    """One login = one session = one refresh-token family."""

    __tablename__ = "auth_sessions"
    __table_args__ = (
        CheckConstraint(
            "revoke_reason IS NULL OR revoke_reason IN ("
            + ", ".join(f"'{r}'" for r in REVOKE_REASONS)
            + ")",
            name="revoke_reason_valid",
        ),
        Index("ix_auth_sessions_user_id", "user_id"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    created_at: Mapped[datetime] = created_at_col()
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    absolute_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoke_reason: Mapped[str | None] = mapped_column(String(32))


class RefreshToken(Base):
    __tablename__ = "refresh_tokens"
    __table_args__ = (Index("ix_refresh_tokens_session_id", "session_id"),)

    id: Mapped[uuid.UUID] = uuid_pk()
    session_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("auth_sessions.id", ondelete="CASCADE"), nullable=False
    )
    # SHA-256 of a 256-bit random token: a database read yields no usable tokens.
    token_hash: Mapped[bytes] = mapped_column(LargeBinary(32), nullable=False, unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = created_at_col()


class AuthEvent(Base):
    """Append-only audit/throttle log. Identifiers are HMAC-pseudonymised."""

    __tablename__ = "auth_events"
    __table_args__ = (
        CheckConstraint(
            "kind IN (" + ", ".join(f"'{k}'" for k in AUTH_EVENT_KINDS) + ")", name="kind_valid"
        ),
        Index("ix_auth_events_email_hmac_created_at", "email_hmac", "created_at"),
        Index("ix_auth_events_ip_hmac_created_at", "ip_hmac", "created_at"),
        Index("ix_auth_events_kind_created_at", "kind", "created_at"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    # No FK: the audit trail must survive user deletion.
    user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    email_hmac: Mapped[bytes | None] = mapped_column(LargeBinary(32))
    ip_hmac: Mapped[bytes | None] = mapped_column(LargeBinary(32))
    created_at: Mapped[datetime] = created_at_col()
