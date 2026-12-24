"""Credentials for schema migrations and maintenance tasks.

Deliberately separate from ``Settings``: the API process never receives migrator
credentials. Only the one-shot ``migrate`` container, maintenance scripts and the test
harness load this. Secret file: ``/run/secrets/patramiq_migrator_db_password``.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.db.session import build_ssl_context

_SECRETS_DIR = "/run/secrets"
_ROLE_RE = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")


class MigrationSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="PATRAMIQ_",
        env_file=None,
        secrets_dir=_SECRETS_DIR if os.path.isdir(_SECRETS_DIR) else None,
        extra="ignore",
        frozen=True,
        hide_input_in_errors=True,
    )

    db_host: str = "localhost"
    db_port: int = Field(default=5432, gt=0, lt=65536)
    db_name: str = "patramiq"
    db_ssl_mode: Literal["disable", "verify-full"] = "verify-full"
    db_ssl_root_cert: Path | None = None
    migrator_db_user: str = "patramiq_migrator"
    migrator_db_password: SecretStr = SecretStr("")
    # Runtime role that receives DML grants and is subject to RLS.
    app_db_role: str = "patramiq_app"
    # Document processing roles (created by initdb/20-processing-roles.sh, not by Alembic).
    worker_db_role: str = "patramiq_worker"
    broker_db_role: str = "patramiq_broker"
    # Chunking and vector indexing (created by initdb/30-indexer-role.sh).
    indexer_db_role: str = "patramiq_indexer"

    @field_validator(
        "app_db_role", "migrator_db_user", "worker_db_role", "broker_db_role", "indexer_db_role"
    )
    @classmethod
    def _valid_identifier(cls, v: str) -> str:
        # Interpolated into GRANT statements as an identifier: strict allowlist.
        if not _ROLE_RE.fullmatch(v):
            raise ValueError("invalid role name")
        return v

    def url(self) -> URL:
        return URL.create(
            drivername="postgresql+asyncpg",
            username=self.migrator_db_user,
            password=self.migrator_db_password.get_secret_value() or None,
            host=self.db_host,
            port=self.db_port,
            database=self.db_name,
        )

    def create_engine(self, **kwargs: Any) -> AsyncEngine:
        return create_async_engine(
            self.url(),
            connect_args={
                "ssl": build_ssl_context(self.db_ssl_mode, self.db_ssl_root_cert),
                "server_settings": {"application_name": "patramiq-migrate"},
            },
            hide_parameters=True,
            **kwargs,
        )
