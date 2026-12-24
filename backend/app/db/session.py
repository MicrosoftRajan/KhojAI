"""Async SQLAlchemy engine and session factory.

TLS: with ``db_ssl_mode=verify-full`` the server certificate chain is verified against
``db_ssl_root_cert`` *and* the hostname is checked (equivalent to libpq verify-full).
A server-side statement timeout bounds runaway queries.
"""

from __future__ import annotations

import ssl
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.config import ServiceSettings


def build_ssl_context(mode: str, root_cert: Path | None) -> ssl.SSLContext | bool:
    if mode == "disable":
        return False
    ctx = ssl.create_default_context(
        purpose=ssl.Purpose.SERVER_AUTH, cafile=str(root_cert) if root_cert else None
    )
    ctx.check_hostname = True
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


def create_engine(settings: ServiceSettings, application_name: str = "patramiq-api") -> AsyncEngine:
    connect_args: dict[str, Any] = {
        "ssl": build_ssl_context(settings.db_ssl_mode, settings.db_ssl_root_cert),
        "timeout": settings.db_connect_timeout_s,
        "server_settings": {
            "application_name": application_name,
            "statement_timeout": str(settings.db_statement_timeout_ms),
            "idle_in_transaction_session_timeout": "30000",
        },
    }
    return create_async_engine(
        settings.database_url(),
        connect_args=connect_args,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_pre_ping=True,
        pool_recycle=1800,
        hide_parameters=True,  # keep bound values out of SQLAlchemy error messages/logs
    )


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False, autoflush=False)


async def ping(engine: AsyncEngine) -> None:
    async with engine.connect() as conn:
        await conn.execute(text("SELECT 1"))
