"""Working under a database lease: renew it, and stop everything once it is lost."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.repositories.processing import LeaseLostError
from app.db.tenancy import lease_transaction

logger = logging.getLogger("patramiq.lease")

Heartbeat = Callable[[AsyncSession, int], Awaitable[None]]


async def keep_lease(
    sessions: async_sessionmaker[AsyncSession],
    heartbeat: Heartbeat,
    token: str,
    lease_s: int,
    renewed_at: float,
) -> None:
    """Renews every quarter of the lease, forever. If the database cannot be reached until the
    lease has run out, another worker may own the job: raises, even without an answer."""
    while True:
        await asyncio.sleep(lease_s / 4)
        asked_at = time.monotonic()
        left = renewed_at + lease_s - asked_at
        if left <= 0:
            raise LeaseLostError
        try:
            async with (
                asyncio.timeout(left),
                sessions() as session,
                lease_transaction(session, token),
            ):
                await heartbeat(session, lease_s)
            renewed_at = asked_at
        except (SQLAlchemyError, OSError):  # includes TimeoutError
            logger.warning("heartbeat_failed")


async def while_leased[T](
    sessions: async_sessionmaker[AsyncSession],
    heartbeat: Heartbeat,
    token: str,
    lease_s: int,
    claimed_at: float,
    work: Callable[[], Awaitable[T]],
) -> T:
    """``work()``, cancelled at once when the lease is lost. Raises LeaseLostError then."""
    lost = False
    try:
        async with asyncio.TaskGroup() as group:
            beat = group.create_task(keep_lease(sessions, heartbeat, token, lease_s, claimed_at))
            result = await work()
            beat.cancel()
    except* LeaseLostError:
        lost = True
    if lost:
        raise LeaseLostError
    return result
