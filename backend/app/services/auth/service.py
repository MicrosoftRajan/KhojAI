"""Authentication use cases: register, login, refresh (rotation + reuse detection),
logout, and per-request access-token validation."""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.core.client_ip import hmac_identifier, throttle_key
from app.core.exceptions import AppError, AuthenticationError
from app.db.models import User, Workspace
from app.db.repositories import auth as auth_repo
from app.db.repositories import users as users_repo
from app.db.repositories import workspaces as ws_repo
from app.db.tenancy import tenant_transaction
from app.services.auth import throttle
from app.services.auth.credentials import check_password_policy, normalize_email
from app.services.auth.password import PasswordHasher
from app.services.auth.tokens import TokenService, hash_refresh_token, new_refresh_token

logger = logging.getLogger(__name__)


class InvalidCredentialsError(AuthenticationError):
    code = "invalid_credentials"
    message = "Invalid email or password."


class EmailUnavailableError(AppError):
    status_code = 409
    code = "email_unavailable"
    message = "This email address cannot be used to register."


@dataclass(frozen=True, slots=True)
class Principal:
    user_id: uuid.UUID
    session_id: uuid.UUID


@dataclass(frozen=True, slots=True)
class IssuedTokens:
    access_token: str
    expires_in: int
    refresh_token: str
    refresh_max_age: int


class AuthService:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._hasher = PasswordHasher(settings)
        self._tokens = TokenService(settings)

    # ---- helpers -------------------------------------------------------------------
    def _email_hmac(self, email_normalized: str) -> bytes:
        return hmac_identifier(self._settings.identifier_key, "email", email_normalized)

    def _ip_hmac(self, ip: str) -> bytes:
        return hmac_identifier(self._settings.identifier_key, "ip", throttle_key(ip))

    async def _record(
        self, session: AsyncSession, kind: str, **ids: bytes | uuid.UUID | None
    ) -> None:
        """Audit event in its own committed transaction (survives a later rollback)."""
        async with tenant_transaction(session, None):
            await auth_repo.record_event(session, kind, **ids)  # type: ignore[arg-type]

    async def _issue(
        self, session: AsyncSession, user_id: uuid.UUID, now: datetime
    ) -> IssuedTokens:
        s = self._settings
        auth_session = await auth_repo.create_session(
            session, user_id, now + timedelta(seconds=s.session_absolute_ttl_s)
        )
        raw, digest = new_refresh_token()
        expires = min(
            now + timedelta(seconds=s.refresh_token_ttl_s), auth_session.absolute_expires_at
        )
        await auth_repo.add_refresh_token(session, auth_session.id, digest, expires)
        return IssuedTokens(
            access_token=self._tokens.issue_access(user_id, auth_session.id, now),
            expires_in=self._tokens.access_ttl_s,
            refresh_token=raw,
            refresh_max_age=int((expires - now).total_seconds()),
        )

    # ---- use cases -----------------------------------------------------------------
    async def register(
        self, session: AsyncSession, email: str, password: str, workspace_name: str | None, ip: str
    ) -> tuple[User, Workspace]:
        # Atomic check-and-reserve: every attempt (valid or not) counts toward the IP limit.
        await throttle.reserve_register(session, self._settings, self._ip_hmac(ip))

        email_normalized = normalize_email(email)
        check_password_policy(password, email_normalized)
        password_hash = await self._hasher.hash(password)

        user_id = uuid.uuid4()
        try:
            async with tenant_transaction(session, user_id):
                user = User(
                    id=user_id, email_normalized=email_normalized, password_hash=password_hash
                )
                session.add(user)
                await session.flush()
                workspace = await ws_repo.create_with_owner(
                    session, (workspace_name or "My workspace").strip(), user_id
                )
                await auth_repo.record_event(session, "register", user_id=user_id)
        except IntegrityError as exc:
            if "uq_users_email_normalized" in str(exc.orig):
                raise EmailUnavailableError from None
            raise
        logger.info("user_registered", extra={"user_id": str(user_id)})
        return user, workspace

    async def login(
        self, session: AsyncSession, email: str, password: str, ip: str
    ) -> IssuedTokens:
        now = datetime.now(UTC)
        ip_hmac = self._ip_hmac(ip)
        try:
            email_normalized = normalize_email(email)
        except AppError:
            # Same response as a wrong password: do not reveal validation details here.
            await throttle.reserve_login(session, self._settings, email_hmac=None, ip_hmac=ip_hmac)
            await self._hasher.verify_dummy(password)
            await self._record(session, "login_fail", ip_hmac=ip_hmac)
            raise InvalidCredentialsError from None
        email_hmac = self._email_hmac(email_normalized)

        # Atomic check-and-reserve before Argon2: parallel guesses cannot pass together.
        await throttle.reserve_login(
            session, self._settings, email_hmac=email_hmac, ip_hmac=ip_hmac
        )

        async with tenant_transaction(session, None):
            user = await users_repo.get_by_email(session, email_normalized)
            user_id = user.id if user else None
            stored_hash = user.password_hash if user else None
            active = bool(user and user.is_active)

        if stored_hash is None:
            await self._hasher.verify_dummy(password)  # equalise timing for unknown emails
            valid = False
        else:
            valid = await self._hasher.verify(stored_hash, password)

        if not valid or not active or user_id is None:
            await self._record(
                session, "login_fail", user_id=user_id, email_hmac=email_hmac, ip_hmac=ip_hmac
            )
            raise InvalidCredentialsError

        new_hash = (
            await self._hasher.hash(password)
            if stored_hash and self._hasher.needs_rehash(stored_hash)
            else None
        )
        async with tenant_transaction(session, None):
            # Ordered against concurrent reservations for this email, so login_ok resets
            # only the attempts that were reserved before it.
            await throttle.lock(session, throttle.LockNamespace.LOGIN_EMAIL, email_hmac)
            db_user = await session.get(User, user_id, with_for_update=True)
            if db_user is None or not db_user.is_active:
                raise InvalidCredentialsError
            db_user.last_login_at = now
            if new_hash:
                db_user.password_hash = new_hash
            tokens = await self._issue(session, user_id, now)
            await auth_repo.record_event(
                session, "login_ok", user_id=user_id, email_hmac=email_hmac, ip_hmac=ip_hmac
            )
        logger.info("login_succeeded", extra={"user_id": str(user_id)})
        return tokens

    async def refresh(self, session: AsyncSession, raw_token: str | None, ip: str) -> IssuedTokens:
        # Postgres-backed per-IP budget (shared by all instances); missing or garbage
        # cookies count too.
        await throttle.reserve_refresh(session, self._settings, self._ip_hmac(ip))
        if not raw_token:
            raise AuthenticationError
        digest = hash_refresh_token(raw_token)  # rejects malformed tokens
        now = datetime.now(UTC)
        reuse_session: uuid.UUID | None = None
        reuse_user: uuid.UUID | None = None

        async with tenant_transaction(session, None):
            found = await auth_repo.lock_refresh_token(session, digest)
            if found is None:
                raise AuthenticationError
            token, auth_session = found
            if token.used_at is not None:
                # A rotated token was presented again: assume theft, kill the family.
                await auth_repo.revoke_session(session, auth_session.id, "reuse_detected", now)
                await auth_repo.record_event(
                    session,
                    "refresh_reuse",
                    user_id=auth_session.user_id,
                    ip_hmac=self._ip_hmac(ip),
                )
                reuse_session, reuse_user = auth_session.id, auth_session.user_id
            else:
                if (
                    token.expires_at <= now
                    or auth_session.revoked_at is not None
                    or auth_session.absolute_expires_at <= now
                ):
                    raise AuthenticationError
                user = await session.get(User, auth_session.user_id)
                if user is None or not user.is_active:
                    raise AuthenticationError
                token.used_at = now
                auth_session.last_used_at = now
                raw, new_digest = new_refresh_token()
                expires = min(
                    now + timedelta(seconds=self._settings.refresh_token_ttl_s),
                    auth_session.absolute_expires_at,
                )
                await auth_repo.add_refresh_token(session, auth_session.id, new_digest, expires)
                await auth_repo.record_event(session, "refresh_ok", user_id=auth_session.user_id)
                issued = IssuedTokens(
                    access_token=self._tokens.issue_access(
                        auth_session.user_id, auth_session.id, now
                    ),
                    expires_in=self._tokens.access_ttl_s,
                    refresh_token=raw,
                    refresh_max_age=int((expires - now).total_seconds()),
                )
        if reuse_session is not None:
            logger.warning(
                "refresh_token_reuse_detected",
                extra={"user_id": str(reuse_user), "session_id": str(reuse_session)},
            )
            raise AuthenticationError
        return issued

    async def logout(self, session: AsyncSession, raw_token: str | None) -> None:
        """Idempotent: unknown or malformed tokens are ignored."""
        if not raw_token:
            return
        try:
            digest = hash_refresh_token(raw_token)
        except AuthenticationError:
            return
        now = datetime.now(UTC)
        async with tenant_transaction(session, None):
            found = await auth_repo.lock_refresh_token(session, digest)
            if found is None:
                return
            _, auth_session = found
            if auth_session.revoked_at is None:
                await auth_repo.revoke_session(session, auth_session.id, "logout", now)
                await auth_repo.record_event(session, "logout", user_id=auth_session.user_id)

    async def authenticate(self, session: AsyncSession, access_token: str) -> Principal:
        claims = self._tokens.decode_access(access_token)
        async with tenant_transaction(session, None):
            alive = await auth_repo.load_active_principal(
                session, claims.session_id, claims.user_id, datetime.now(UTC)
            )
        if not alive:
            raise AuthenticationError
        return Principal(user_id=claims.user_id, session_id=claims.session_id)
