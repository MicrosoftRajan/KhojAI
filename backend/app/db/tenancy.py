"""Per-transaction tenant context for PostgreSQL row-level security.

``app.user_id`` is set with ``set_config(..., is_local => true)``: it is parameterised
(no SQL injection) and scoped to the current transaction, so it can never leak to the
next request that reuses the pooled connection. Code that touches RLS-protected tables
outside ``tenant_transaction`` sees no rows (fail closed).
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession


async def set_tenant_user(session: AsyncSession, user_id: uuid.UUID | None) -> None:
    value = str(user_id) if user_id is not None else ""
    await session.execute(select(func.set_config("app.user_id", value, True)))


@asynccontextmanager
async def tenant_transaction(
    session: AsyncSession, user_id: uuid.UUID | None
) -> AsyncIterator[AsyncSession]:
    """Open a transaction with RLS context; commits on success, rolls back on error."""
    if session.in_transaction():
        # A stray autobegun transaction would run without (or with stale) tenant context.
        await session.rollback()
    async with session.begin():
        await set_tenant_user(session, user_id)
        yield session
