"""Application configuration.

All configuration comes from environment variables (prefix ``PATRAMIQ_``) or, for secrets,
from Docker/Kubernetes secret files mounted under ``/run/secrets`` (file name = field name).
Secrets are typed as ``SecretStr`` so they are never rendered in reprs or logs.

Non-development environments refuse to start with insecure settings (fail closed).
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL

_SECRETS_DIR = "/run/secrets"

Environment = Literal["dev", "test", "staging", "prod"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="PATRAMIQ_",
        env_file=None,  # .env loading is opt-in via the process environment / compose
        secrets_dir=_SECRETS_DIR if os.path.isdir(_SECRETS_DIR) else None,
        extra="ignore",
        frozen=True,
        hide_input_in_errors=True,  # validation errors must never echo secret values
    )

    # --- General ---
    env: Environment = "dev"
    app_name: str = "PatramIQ"
    api_prefix: str = "/api/v1"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    expose_docs: bool = False

    # --- HTTP hardening ---
    cors_allowed_origins: list[str] = Field(default_factory=list)
    trusted_hosts: list[str] = Field(default_factory=lambda: ["localhost", "127.0.0.1"])
    max_request_body_bytes: int = Field(default=1_048_576, gt=0)  # 1 MiB default for JSON APIs

    # --- PostgreSQL ---
    db_host: str = "localhost"
    db_port: int = Field(default=5432, gt=0, lt=65536)
    db_name: str = "patramiq"
    db_user: str = "patramiq_app"
    db_password: SecretStr = SecretStr("")
    db_ssl_mode: Literal["disable", "verify-full"] = "verify-full"
    db_ssl_root_cert: Path | None = None
    db_pool_size: int = Field(default=5, gt=0)
    db_max_overflow: int = Field(default=5, ge=0)
    db_connect_timeout_s: float = Field(default=5.0, gt=0)
    db_statement_timeout_ms: int = Field(default=15_000, gt=0)

    # --- Qdrant ---
    qdrant_url: str = "http://localhost:6333"
    qdrant_api_key: SecretStr | None = None
    qdrant_timeout_s: int = Field(default=5, gt=0)
    # Plain HTTP to Qdrant is allowed outside dev only on an isolated internal network,
    # and only when explicitly acknowledged.
    qdrant_allow_insecure_transport: bool = False

    # --- Health checks ---
    readiness_timeout_s: float = Field(default=3.0, gt=0)

    @property
    def is_production_like(self) -> bool:
        return self.env in ("staging", "prod")

    def database_url(self) -> URL:
        """Build the async SQLAlchemy URL; URL.create escapes credentials safely."""
        return URL.create(
            drivername="postgresql+asyncpg",
            username=self.db_user,
            password=self.db_password.get_secret_value() or None,
            host=self.db_host,
            port=self.db_port,
            database=self.db_name,
        )

    @model_validator(mode="after")
    def _enforce_secure_defaults(self) -> Settings:
        if not self.is_production_like:
            return self

        problems: list[str] = []
        if self.expose_docs:
            problems.append("expose_docs must be false")
        if "*" in self.cors_allowed_origins:
            problems.append("cors_allowed_origins must not contain '*'")
        if not self.trusted_hosts or "*" in self.trusted_hosts:
            problems.append("trusted_hosts must be an explicit allowlist")
        if self.db_ssl_mode != "verify-full":
            problems.append("db_ssl_mode must be verify-full")
        if self.db_ssl_root_cert is None:
            problems.append("db_ssl_root_cert is required")
        if not self.db_password.get_secret_value():
            problems.append("db_password is required")
        if self.db_user in ("postgres", "root"):
            problems.append("db_user must be a least-privilege application role")
        if self.qdrant_api_key is None or not self.qdrant_api_key.get_secret_value():
            problems.append("qdrant_api_key is required")
        if self.qdrant_url.startswith("http://") and not self.qdrant_allow_insecure_transport:
            problems.append("qdrant_url must use https (or acknowledge an isolated network)")
        if self.log_level == "DEBUG":
            problems.append("log_level must not be DEBUG")

        if problems:
            # Field names only; never echo values.
            raise ValueError("Insecure configuration for " + self.env + ": " + "; ".join(problems))
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
