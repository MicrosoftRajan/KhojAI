"""Argon2id password hashing with bounded concurrency.

Each hash allocates ``argon2_memory_kib`` of memory. Hashing runs in worker threads
(argon2-cffi releases the GIL) behind a capacity limiter, so a burst of logins cannot
exhaust container memory or starve the event loop.
"""

from __future__ import annotations

import logging
import secrets

import anyio
from argon2 import PasswordHasher as _Argon2Hasher
from argon2 import Type
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from app.config import Settings

logger = logging.getLogger(__name__)


class PasswordHasher:
    def __init__(self, settings: Settings) -> None:
        self._hasher = _Argon2Hasher(
            time_cost=settings.argon2_time_cost,
            memory_cost=settings.argon2_memory_kib,
            parallelism=settings.argon2_parallelism,
            hash_len=32,
            salt_len=16,
            type=Type.ID,
        )
        self._limiter = anyio.CapacityLimiter(settings.password_hash_concurrency)
        # Verified when the account does not exist, so both paths cost one Argon2 run
        # (prevents user enumeration through response timing).
        self._dummy_hash = self._hasher.hash(secrets.token_urlsafe(32))

    async def hash(self, password: str) -> str:
        return await anyio.to_thread.run_sync(self._hasher.hash, password, limiter=self._limiter)

    async def verify(self, password_hash: str, password: str) -> bool:
        def _verify() -> bool:
            try:
                return self._hasher.verify(password_hash, password)
            except VerifyMismatchError:
                return False
            except (InvalidHashError, VerificationError):
                logger.error("password_hash_unverifiable")
                return False

        return await anyio.to_thread.run_sync(_verify, limiter=self._limiter)

    async def verify_dummy(self, password: str) -> None:
        await self.verify(self._dummy_hash, password)

    def needs_rehash(self, password_hash: str) -> bool:
        try:
            return self._hasher.check_needs_rehash(password_hash)
        except InvalidHashError:
            return True
