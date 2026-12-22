from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import User


async def get_by_email(session: AsyncSession, email_normalized: str) -> User | None:
    return (
        await session.execute(select(User).where(User.email_normalized == email_normalized))
    ).scalar_one_or_none()


async def create(session: AsyncSession, email_normalized: str, password_hash: str) -> User:
    user = User(id=uuid.uuid4(), email_normalized=email_normalized, password_hash=password_hash)
    session.add(user)
    await session.flush()
    return user
