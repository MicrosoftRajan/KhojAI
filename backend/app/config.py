"""Application configuration.

All configuration comes from environment variables (prefix ``PATRAMIQ_``) or, for secrets,
from Docker/Kubernetes secret files mounted under ``/run/secrets`` (file name = env var
name in lower case, e.g. ``patramiq_db_password``). Secrets are typed as ``SecretStr`` so
they are never rendered in reprs or logs.

Non-development environments refuse to start with insecure settings (fail closed).
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import os
import re
import secrets
from functools import lru_cache
from pathlib import Path
from typing import Literal, Self

from pydantic import Field, PrivateAttr, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL

from app.services.embeddings.catalog import CATALOG

_SECRETS_DIR = "/run/secrets"
_KID_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_MIN_KEY_BYTES = 32

Environment = Literal["dev", "test", "staging", "prod"]

logger = logging.getLogger(__name__)


def _b64decode(value: str) -> bytes:
    padded = value + "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(padded.encode())


def is_scoped_token(value: str, wanted: Literal["r", "rw"]) -> bool:
    """True for a Qdrant token that grants only ``wanted`` access to named collections.
    The signature is Qdrant's to check; this catches a deployment that hands out too much."""
    parts = value.split(".")
    if len(parts) != 3:
        return False
    try:
        claims = json.loads(_b64decode(parts[1]))
    except ValueError:  # includes binascii, Unicode and JSON errors
        return False
    access = claims.get("access") if isinstance(claims, dict) else None
    return (
        isinstance(access, list)
        and bool(access)
        and isinstance(claims.get("exp"), int)
        and all(
            isinstance(a, dict) and a.get("access") == wanted and bool(a.get("collection"))
            for a in access
        )
    )


class ServiceSettings(BaseSettings):
    """What every service needs: environment, logging and its own database role. A worker loads a
    subclass of this, so it never asks for the API's signing keys or tokens."""

    model_config = SettingsConfigDict(
        env_prefix="PATRAMIQ_",
        env_file=None,  # .env loading is opt-in via the process environment / compose
        secrets_dir=_SECRETS_DIR if os.path.isdir(_SECRETS_DIR) else None,
        extra="ignore",
        frozen=True,
        hide_input_in_errors=True,  # validation errors must never echo secret values
    )

    env: Environment = "dev"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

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

    def service_problems(self) -> list[str]:
        """Insecure settings that no staging or production service may start with."""
        problems: list[str] = []
        if self.db_ssl_mode != "verify-full":
            problems.append("db_ssl_mode must be verify-full")
        if self.db_ssl_root_cert is None:
            problems.append("db_ssl_root_cert is required")
        if not self.db_password.get_secret_value():
            problems.append("db_password is required")
        if self.db_user in ("postgres", "root", "patramiq_migrator"):
            problems.append("db_user must be the least-privilege application role")
        if self.log_level == "DEBUG":
            problems.append("log_level must not be DEBUG")
        return problems


class QdrantSettings(ServiceSettings):  # not BaseSettings: that would reset model_config
    """For the services that talk to Qdrant, each with its own collection-scoped token."""

    qdrant_url: str = "http://localhost:6333"
    # Minted by scripts/mint_qdrant_token.py. Qdrant's admin key is refused in staging/prod.
    qdrant_api_key: SecretStr | None = None
    qdrant_timeout_s: int = Field(default=5, gt=0)
    # Plain HTTP to Qdrant is allowed outside dev only on an isolated internal network,
    # and only when explicitly acknowledged.
    qdrant_allow_insecure_transport: bool = False

    def qdrant_problems(self, access: Literal["r", "rw"]) -> list[str]:
        problems = []
        key = self.qdrant_api_key.get_secret_value() if self.qdrant_api_key else ""
        if not key:
            problems.append("qdrant_api_key is required")
        elif not is_scoped_token(key, access):
            kind = "read-only" if access == "r" else "read-write"
            problems.append(f"qdrant_api_key must be a {kind} collection token, not an admin key")
        if self.qdrant_url.startswith("http://") and not self.qdrant_allow_insecure_transport:
            problems.append("qdrant_url must use https (or acknowledge an isolated network)")
        return problems


class EmbedderSettings(ServiceSettings):
    """For the services that turn text into vectors. All must name the same model."""

    # "fake" gives meaningless vectors: development and tests only.
    embedding_provider: Literal["socket", "fake"] = "socket"
    embedding_model: str = "me5-small"
    embedder_socket: Path = Path("/run/patramiq-embed/embed.sock")

    @model_validator(mode="after")
    def _known_model(self) -> Self:
        if self.embedding_model not in CATALOG:
            raise ValueError("embedding_model is not in the catalog")
        return self

    def embedder_problems(self) -> list[str]:
        if self.embedding_provider == "fake":
            return ["embedding_provider must be a real provider"]
        return []


class Settings(QdrantSettings, EmbedderSettings):
    # --- General ---
    app_name: str = "PatramIQ"
    api_prefix: str = "/api/v1"
    expose_docs: bool = False

    # --- HTTP hardening ---
    # Also the allowlist for the Origin check on cookie-authenticated endpoints (CSRF).
    cors_allowed_origins: list[str] = Field(default_factory=list)
    trusted_hosts: list[str] = Field(default_factory=lambda: ["localhost", "127.0.0.1"])
    max_request_body_bytes: int = Field(default=1_048_576, gt=0)  # 1 MiB default for JSON APIs

    # --- Health checks ---
    readiness_timeout_s: float = Field(default=3.0, gt=0)

    # --- Access tokens (JWT, HS256) ---
    # JSON object {"<kid>": "<base64url key of >= 32 bytes>", ...}; multiple keys allow
    # rotation (verify with any, sign with the active one).
    jwt_signing_keys: SecretStr | None = None
    jwt_active_kid: str | None = None
    jwt_issuer: str = "patramiq"
    jwt_audience: str = "patramiq-api"
    access_token_ttl_s: int = Field(default=600, ge=60, le=3600)

    # --- Refresh tokens / sessions ---
    refresh_token_ttl_s: int = Field(default=7 * 24 * 3600, ge=3600)
    session_absolute_ttl_s: int = Field(default=30 * 24 * 3600, ge=3600)
    refresh_cookie_secure: bool = True

    # HMAC key for pseudonymising emails/IPs in auth events and throttling.
    identifier_hash_key: SecretStr | None = None

    # --- Password hashing (Argon2id, OWASP profile) ---
    argon2_time_cost: int = Field(default=2, ge=1)
    argon2_memory_kib: int = Field(default=19_456, ge=8_192)
    argon2_parallelism: int = Field(default=1, ge=1)
    password_hash_concurrency: int = Field(default=4, ge=1, le=32)

    # --- Throttling (Postgres-backed, keyed on HMACs) ---
    login_email_max_failures: int = Field(default=5, ge=1)
    login_email_window_s: int = Field(default=900, ge=60)
    login_backoff_max_s: int = Field(default=900, ge=1)
    login_ip_max_attempts: int = Field(default=30, ge=1)
    login_ip_window_s: int = Field(default=900, ge=60)
    register_ip_max: int = Field(default=5, ge=1)
    register_ip_window_s: int = Field(default=3600, ge=60)
    member_add_max_per_hour: int = Field(default=30, ge=1)
    refresh_ip_per_minute: int = Field(default=30, ge=1)

    # --- Documents & storage (Phase 3) ---
    storage_backend: Literal["local"] = "local"
    # Dedicated volume, outside any served directory; must be absolute.
    storage_local_root: Path = Path("/var/lib/patramiq/storage")
    max_upload_bytes: int = Field(default=50 * 1024 * 1024, ge=1024, le=1024**3)
    max_pdf_pages: int = Field(default=500, ge=1, le=10_000)
    upload_max_per_hour: int = Field(default=30, ge=1)
    upload_concurrency: int = Field(default=4, ge=1, le=64)
    upload_idle_timeout_s: float = Field(default=30.0, gt=0, le=300)
    upload_total_timeout_s: float = Field(default=300.0, gt=0, le=3600)
    # "isolated": separate container without network, secrets or storage (required in
    # staging/prod). "subprocess": local development and tests only; NOT an isolation boundary.
    pdf_probe_mode: Literal["isolated", "subprocess"] = "isolated"
    pdf_probe_socket: Path = Path("/run/patramiq-probe/probe.sock")
    # Must exceed the service's own queue wait + per-PDF timeout (10 + 20 s by default).
    pdf_probe_service_timeout_s: float = Field(default=45.0, gt=0, le=300)
    pdf_probe_queue_timeout_s: float = Field(default=30.0, gt=0, le=300)
    pdf_probe_concurrency: int = Field(default=2, ge=1, le=16)
    # The next three apply to "subprocess" mode; the isolated service fixes its own limits.
    pdf_probe_timeout_s: float = Field(default=20.0, gt=0, le=120)
    pdf_probe_memory_mb: int = Field(default=256, ge=128, le=4096)
    pdf_probe_cpu_s: int = Field(default=10, ge=1, le=120)

    # --- Processing (Phase 4) ---
    process_max_per_hour: int = Field(default=20, ge=1)  # requests per user
    index_max_per_hour: int = Field(default=20, ge=1)  # requests per user
    process_max_pages_per_day: int = Field(default=1000, ge=1)  # per workspace

    # --- Questions (Phase 6) ---
    # Per try, of two. Must exceed the time of one indexing batch, which a question waits for:
    # up to 2.4 s with me5-small on 2 CPUs (docs/rag.md).
    query_embed_timeout_s: float = Field(default=5.0, gt=0, le=30)

    # Cosine similarity below which the model is not asked. Only valid for one embedding model and
    # set from evaluation data (docs/evaluation.md). None: not calibrated, refused in staging/prod.
    ask_min_similarity: float | None = Field(default=None, ge=0, le=1)
    ask_timeout_s: float = Field(default=75.0, gt=0, le=300)  # whole request
    ask_max_per_hour: int = Field(default=30, ge=1)  # per user
    ask_max_active: int = Field(default=2, ge=1)  # at the same time, per user
    ask_max_tokens_per_day: int = Field(default=500_000, ge=1)  # per workspace, last 24 hours

    # --- Language model ---
    # "patram": through the Patram gateway. "fake": development and tests only.
    llm_provider: Literal["anthropic", "patram", "fake"] = "anthropic"
    # The model and effort are for "anthropic"; the gateway fixes Patram's.
    llm_model: str = Field(default="claude-opus-5-6", pattern=r"^[a-z0-9.-]{1,64}$")
    llm_effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    llm_max_tokens: int = Field(default=8000, ge=1000, le=32_000)  # includes thinking
    llm_timeout_s: float = Field(default=60.0, gt=0, le=300)  # per try, of two
    llm_refusal_fallback: bool = True  # Anthropic may answer with another of its models
    anthropic_api_key: SecretStr | None = None
    patram_socket: Path = Path("/run/patramiq-patram/patram.sock")
    # Excerpts of documents leave this system. Staging and production start only after somebody
    # has decided that this is allowed for real documents.
    llm_real_documents_approved: bool = False

    _jwt_keyring: dict[str, bytes] = PrivateAttr(default_factory=dict)
    _active_kid: str = PrivateAttr(default="")
    _identifier_key: bytes = PrivateAttr(default=b"")

    @property
    def jwt_keyring(self) -> dict[str, bytes]:
        return dict(self._jwt_keyring)

    @property
    def jwt_signing_kid(self) -> str:
        return self._active_kid

    @property
    def identifier_key(self) -> bytes:
        return self._identifier_key

    @model_validator(mode="after")
    def _load_crypto_material(self) -> Settings:
        """Parse key material; generate ephemeral keys only outside staging/prod."""
        if self.jwt_signing_keys is not None and self.jwt_signing_keys.get_secret_value():
            try:
                raw = json.loads(self.jwt_signing_keys.get_secret_value())
            except json.JSONDecodeError as exc:
                raise ValueError("jwt_signing_keys must be a JSON object") from exc
            if not isinstance(raw, dict) or not raw:
                raise ValueError("jwt_signing_keys must be a non-empty JSON object")
            keyring: dict[str, bytes] = {}
            for kid, encoded in raw.items():
                if not isinstance(kid, str) or not _KID_RE.fullmatch(kid):
                    raise ValueError("jwt_signing_keys contains an invalid kid")
                try:
                    key = _b64decode(str(encoded))
                except (binascii.Error, ValueError) as exc:
                    raise ValueError("jwt_signing_keys contains invalid base64") from exc
                if len(key) < _MIN_KEY_BYTES:
                    raise ValueError("each JWT signing key must be at least 32 bytes")
                keyring[kid] = key
            active = self.jwt_active_kid or (next(iter(keyring)) if len(keyring) == 1 else None)
            if active is None or active not in keyring:
                raise ValueError("jwt_active_kid must name a key in jwt_signing_keys")
            self._jwt_keyring = keyring
            self._active_kid = active
        elif not self.is_production_like:
            logger.warning("jwt_keys_ephemeral: tokens will not survive a restart")
            self._jwt_keyring = {"ephemeral": secrets.token_bytes(32)}
            self._active_kid = "ephemeral"

        if self.identifier_hash_key is not None and self.identifier_hash_key.get_secret_value():
            key_bytes = self.identifier_hash_key.get_secret_value().encode()
            if len(key_bytes) < _MIN_KEY_BYTES:
                raise ValueError("identifier_hash_key must be at least 32 bytes")
            self._identifier_key = key_bytes
        elif not self.is_production_like:
            self._identifier_key = secrets.token_bytes(32)
        return self

    @model_validator(mode="after")
    def _enforce_secure_defaults(self) -> Settings:
        problems: list[str] = []
        if self.session_absolute_ttl_s < self.refresh_token_ttl_s:
            problems.append("session_absolute_ttl_s must be >= refresh_token_ttl_s")
        if problems or not self.is_production_like:
            if problems:
                raise ValueError("Invalid configuration: " + "; ".join(problems))
            return self

        if self.expose_docs:
            problems.append("expose_docs must be false")
        if "*" in self.cors_allowed_origins:
            problems.append("cors_allowed_origins must not contain '*'")
        if not self.cors_allowed_origins:
            problems.append("cors_allowed_origins is required (Origin check for refresh)")
        if any(not o.startswith("https://") for o in self.cors_allowed_origins):
            problems.append("cors_allowed_origins must use https")
        if not self.trusted_hosts or "*" in self.trusted_hosts:
            problems.append("trusted_hosts must be an explicit allowlist")
        problems += self.service_problems()
        problems += self.qdrant_problems("r")
        problems += self.embedder_problems()
        if self.llm_provider == "fake":
            problems.append("llm_provider must be a real provider")
        if self.llm_provider == "anthropic" and not (
            self.anthropic_api_key and self.anthropic_api_key.get_secret_value().strip()
        ):
            problems.append("anthropic_api_key is required")
        if not self.llm_real_documents_approved:
            problems.append("llm_real_documents_approved must be decided")
        if self.ask_min_similarity is None:
            problems.append("ask_min_similarity must be calibrated")
        if not self._jwt_keyring:
            problems.append("jwt_signing_keys is required")
        if not self._identifier_key:
            problems.append("identifier_hash_key is required")
        if not self.refresh_cookie_secure:
            problems.append("refresh_cookie_secure must be true")
        if self.pdf_probe_mode != "isolated":
            problems.append("pdf_probe_mode must be isolated")
        if not self.storage_local_root.is_absolute():
            problems.append("storage_local_root must be an absolute path")

        if problems:
            # Field names only; never echo values.
            raise ValueError("Insecure configuration for " + self.env + ": " + "; ".join(problems))
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
