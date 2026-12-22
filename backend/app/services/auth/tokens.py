"""Access tokens (JWT HS256 with key rotation) and opaque refresh tokens."""

from __future__ import annotations

import hashlib
import re
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import jwt

from app.config import Settings
from app.core.exceptions import AuthenticationError

_ALGORITHM = "HS256"
_MAX_JWT_LENGTH = 2048
_REQUIRED_CLAIMS = ["exp", "iat", "nbf", "iss", "aud", "sub", "sid", "jti", "typ"]
_REFRESH_RE = re.compile(r"^[A-Za-z0-9_-]{43}$")  # token_urlsafe(32)


@dataclass(frozen=True, slots=True)
class AccessClaims:
    user_id: uuid.UUID
    session_id: uuid.UUID
    jti: str


class TokenService:
    def __init__(self, settings: Settings) -> None:
        self._keys = settings.jwt_keyring
        self._signing_kid = settings.jwt_signing_kid
        self._issuer = settings.jwt_issuer
        self._audience = settings.jwt_audience
        self._ttl = timedelta(seconds=settings.access_token_ttl_s)

    @property
    def access_ttl_s(self) -> int:
        return int(self._ttl.total_seconds())

    def issue_access(
        self, user_id: uuid.UUID, session_id: uuid.UUID, now: datetime | None = None
    ) -> str:
        now = now or datetime.now(UTC)
        claims = {
            "iss": self._issuer,
            "aud": self._audience,
            "sub": str(user_id),
            "sid": str(session_id),
            "jti": uuid.uuid4().hex,
            "typ": "access",
            "iat": now,
            "nbf": now,
            "exp": now + self._ttl,
        }
        return jwt.encode(
            claims,
            self._keys[self._signing_kid],
            algorithm=_ALGORITHM,
            headers={"kid": self._signing_kid},
        )

    def decode_access(self, token: str) -> AccessClaims:
        """Verify signature, algorithm, kid, issuer, audience, lifetime and claim types."""
        if not token or len(token) > _MAX_JWT_LENGTH:
            raise AuthenticationError
        try:
            header = jwt.get_unverified_header(token)
            kid = header.get("kid")
            if header.get("alg") != _ALGORITHM or not isinstance(kid, str) or kid not in self._keys:
                raise AuthenticationError
            payload = jwt.decode(
                token,
                self._keys[kid],
                algorithms=[_ALGORITHM],  # pinned: no "none", no algorithm confusion
                audience=self._audience,
                issuer=self._issuer,
                leeway=10,
                options={"require": _REQUIRED_CLAIMS},
            )
            if payload.get("typ") != "access":
                raise AuthenticationError
            return AccessClaims(
                user_id=uuid.UUID(str(payload["sub"])),
                session_id=uuid.UUID(str(payload["sid"])),
                jti=str(payload["jti"]),
            )
        except (jwt.PyJWTError, ValueError, TypeError, KeyError) as exc:
            raise AuthenticationError from exc


def new_refresh_token() -> tuple[str, bytes]:
    """Return (raw token for the client, SHA-256 digest for storage)."""
    raw = secrets.token_urlsafe(32)
    return raw, hash_refresh_token(raw)


def hash_refresh_token(raw: str) -> bytes:
    if not _REFRESH_RE.fullmatch(raw):
        raise AuthenticationError
    return hashlib.sha256(raw.encode("ascii")).digest()
