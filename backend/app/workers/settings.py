"""Settings of the background services. None of them can hold the API's secrets."""

from __future__ import annotations

from pathlib import Path
from typing import Literal, Self

from pydantic import Field, model_validator

from app.config import QdrantSettings, ServiceSettings
from app.services.embeddings.catalog import CATALOG


class _WorkerBase(ServiceSettings):
    db_pool_size: int = Field(default=2, gt=0)
    db_max_overflow: int = Field(default=1, ge=0)
    broker_socket: Path = Path("/run/patramiq-broker/broker.sock")

    def _problems(self) -> list[str]:
        return []

    @model_validator(mode="after")
    def _enforce_secure_defaults(self) -> Self:
        if self.is_production_like and (problems := self.service_problems() + self._problems()):
            raise ValueError(f"Insecure configuration for {self.env}: " + "; ".join(problems))
        return self


class BrokerSettings(_WorkerBase):
    """The only processing service that can read document storage."""

    db_user: str = "patramiq_broker"
    storage_local_root: Path = Path("/var/lib/patramiq/storage")
    broker_client_uid: int = Field(default=10005, ge=1)
    broker_concurrency: int = Field(default=4, ge=1, le=32)


class IngestionSettings(_WorkerBase):
    db_user: str = "patramiq_worker"
    db_pool_size: int = Field(default=4, gt=0)
    render_socket: Path = Path("/run/patramiq-render/render.sock")
    # Must exceed the renderer's own queue wait + time per page (30 + 30 s by default).
    render_timeout_s: float = Field(default=75.0, gt=0, le=600)
    # "fixture" returns made-up text: development and tests only.
    parser_provider: Literal["fixture"] = "fixture"
    parse_timeout_s: float = Field(default=180.0, gt=0, le=900)
    page_concurrency: int = Field(default=2, ge=1, le=16)
    page_tries: int = Field(default=3, ge=1, le=5)
    lease_s: int = Field(default=120, ge=30, le=600)
    poll_interval_s: float = Field(default=2.0, gt=0, le=60)

    def _problems(self) -> list[str]:
        if self.parser_provider == "fixture":
            return ["parser_provider must be a real provider"]
        return []


class IndexerSettings(_WorkerBase, QdrantSettings):
    db_user: str = "patramiq_indexer"
    qdrant_timeout_s: int = Field(default=10, gt=0, le=30)  # must stay far below the lease
    # "fake" gives meaningless vectors: development and tests only.
    embedding_provider: Literal["socket", "fake"] = "socket"
    embedding_model: str = "me5-small"
    embedder_socket: Path = Path("/run/patramiq-embed/embed.sock")
    tokenizer_path: Path = Path("/models") / "tokenizer.json"
    lease_s: int = Field(default=120, ge=60, le=600)
    poll_interval_s: float = Field(default=2.0, gt=0, le=60)

    @model_validator(mode="after")
    def _known_model(self) -> Self:
        if self.embedding_model not in CATALOG:
            raise ValueError("embedding_model is not in the catalog")
        return self

    def _problems(self) -> list[str]:
        problems = self.qdrant_problems("rw")
        if self.embedding_provider == "fake":
            problems.append("embedding_provider must be a real provider")
        return problems


class IndexAdminSettings(QdrantSettings):
    """scripts/manage_index.py: holds Qdrant's admin key. The database login comes from
    MigrationSettings."""

    qdrant_timeout_s: int = Field(default=30, gt=0)
