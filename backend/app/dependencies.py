"""FastAPI dependency providers. Resources live on ``app.state`` (created in lifespan)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, Request
from qdrant_client import AsyncQdrantClient
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.config import Settings


def get_app_settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def get_engine(request: Request) -> AsyncEngine:
    engine: AsyncEngine = request.app.state.db_engine
    return engine


def get_qdrant(request: Request) -> AsyncQdrantClient:
    client: AsyncQdrantClient = request.app.state.qdrant
    return client


async def get_db_session(request: Request) -> AsyncIterator[AsyncSession]:
    """Request-scoped session. Units of work open their own transactions through
    ``app.db.tenancy.tenant_transaction`` (commit before the response is produced);
    anything left uncommitted is rolled back when the session closes."""
    async with request.app.state.session_factory() as session:
        yield session


SettingsDep = Annotated[Settings, Depends(get_app_settings)]
EngineDep = Annotated[AsyncEngine, Depends(get_engine)]
QdrantDep = Annotated[AsyncQdrantClient, Depends(get_qdrant)]
DbSessionDep = Annotated[AsyncSession, Depends(get_db_session)]
