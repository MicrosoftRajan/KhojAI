"""Embedding spaces, indexing jobs, and the chunks that vectors point back to.

Access rules live in the database (migration 0006): the app role only reads, and the indexer
role reaches only the extraction whose live lease it holds.
"""

from __future__ import annotations

import enum
import hashlib
import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    Computed,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, TSVECTOR, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, created_at_col, updated_at_col, uuid_pk
from app.db.models.processing import JobStatus


class SpaceStatus(enum.StrEnum):
    BUILDING = "building"  # receives new documents, not searched yet
    ACTIVE = "active"  # the one that is searched
    RETIRED = "retired"


class IndexOperation(enum.StrEnum):
    INDEX = "index"
    PURGE = "purge"  # remove a deleted document's vectors


class ChunkKind(enum.StrEnum):
    TEXT = "text"
    TABLE = "table"
    CHART = "chart"


# Never change: it would give every existing chunk a new id.
_CHUNK_NAMESPACE = uuid.UUID("6f0f5bb4-0d0c-5a43-9c39-0f5f3c1f7a52")
# Digits, punctuation and joiners as in migration 0008, which owns this expression. The words of a
# question are prepared in the same way in app/services/rag/query.py.
_PUNCTUATION = "-/.,_:;()[]{}<>|\\+*=~&@#%\"।॥''"  # '' is one escaped quote
SEARCH_VECTOR = (
    "to_tsvector('simple'::regconfig, translate(content, "
    f"'०१२३४५६७८९{_PUNCTUATION}' || chr(8204) || chr(8205), "
    f"'0123456789{' ' * (len(_PUNCTUATION) - 1)}'))"
)
_ACTIVE = text("status IN ('queued', 'processing')")


def chunk_id(source_job_id: uuid.UUID, profile: str, sequence: int, content: str) -> uuid.UUID:
    """The same extraction, profile and content always give the same id, so a retry overwrites
    its vectors instead of adding more."""
    digest = hashlib.sha256(content.encode()).hexdigest()
    return uuid.uuid5(_CHUNK_NAMESPACE, f"{source_job_id}|{profile}|{sequence}|{digest}")


def _in(values: type[enum.StrEnum]) -> str:
    return ", ".join(f"'{v.value}'" for v in values)  # static constants only


def _ref() -> Mapped[uuid.UUID]:
    return mapped_column(UUID(as_uuid=True), nullable=False)


def _ts() -> Mapped[datetime | None]:
    return mapped_column(DateTime(timezone=True))


class EmbeddingSpace(Base):
    """One fixed combination of model, revision, dimension and encoding, with its own Qdrant
    collection. Configuration, not tenant data. Its identity can never change."""

    __tablename__ = "embedding_spaces"
    __table_args__ = (
        UniqueConstraint("slug", name="uq_embedding_spaces_slug"),
        UniqueConstraint("collection", name="uq_embedding_spaces_collection"),
        CheckConstraint(f"status IN ({_in(SpaceStatus)})", name="status_valid"),
        Index(
            "uq_embedding_spaces_active",
            "status",
            unique=True,
            postgresql_where=text("status = 'active'"),
        ),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    slug: Mapped[str] = mapped_column(String(64), nullable=False)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    model_id: Mapped[str] = mapped_column(String(128), nullable=False)
    model_revision: Mapped[str] = mapped_column(String(64), nullable=False)
    dimension: Mapped[int] = mapped_column(Integer, nullable=False)
    encoding_version: Mapped[str] = mapped_column(String(32), nullable=False)
    collection: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="building")
    created_at: Mapped[datetime] = created_at_col()
    updated_at: Mapped[datetime] = updated_at_col()


class EmbeddingJob(Base):
    __tablename__ = "embedding_jobs"
    __table_args__ = (
        ForeignKeyConstraint(
            ["document_id", "workspace_id"],
            ["documents.id", "documents.workspace_id"],
            name="fk_embedding_jobs_document_id_documents",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["source_job_id", "document_id", "workspace_id"],
            ["processing_jobs.id", "processing_jobs.document_id", "processing_jobs.workspace_id"],
            name="fk_embedding_jobs_source_job_id_processing_jobs",
            ondelete="CASCADE",
        ),
        UniqueConstraint("lease_token_hash", name="uq_embedding_jobs_lease_token_hash"),
        CheckConstraint(f"status IN ({_in(JobStatus)})", name="status_valid"),
        Index(
            "uq_embedding_jobs_document_id_space_id_active",
            "document_id",
            "space_id",
            unique=True,
            postgresql_where=_ACTIVE,
        ),
        Index(
            "ix_embedding_jobs_due", "space_id", "run_after", "created_at", postgresql_where=_ACTIVE
        ),
        Index("ix_embedding_jobs_document_id_created_at", "document_id", "created_at"),
        Index("ix_embedding_jobs_workspace_id_created_at", "workspace_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    document_id: Mapped[uuid.UUID] = _ref()
    workspace_id: Mapped[uuid.UUID] = _ref()
    space_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("embedding_spaces.id", ondelete="RESTRICT"), nullable=False
    )
    # The extraction being indexed. NULL for a purge.
    source_job_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    operation: Mapped[str] = mapped_column(String(16), nullable=False)
    chunk_profile: Mapped[str | None] = mapped_column(String(32))  # set when claimed
    requested_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT")
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="queued")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="4")
    max_runtime_s: Mapped[int] = mapped_column(Integer, nullable=False, server_default="7200")
    run_after: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    # Not readable by the app role, so never loaded implicitly.
    lease_token_hash: Mapped[bytes | None] = mapped_column(
        LargeBinary(32), deferred=True, deferred_raiseload=True
    )
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), deferred=True, deferred_raiseload=True
    )
    chunk_count: Mapped[int | None] = mapped_column(Integer)
    skipped_count: Mapped[int | None] = mapped_column(Integer)
    error_code: Mapped[str | None] = mapped_column(String(48))
    created_at: Mapped[datetime] = created_at_col()
    updated_at: Mapped[datetime] = updated_at_col()
    started_at: Mapped[datetime | None] = _ts()
    finished_at: Mapped[datetime | None] = _ts()


class DocumentChunk(Base):
    """A searchable passage. ``id`` is also its Qdrant point id. Untrusted document text."""

    __tablename__ = "document_chunks"
    __table_args__ = (
        ForeignKeyConstraint(
            ["first_page_id", "source_job_id", "document_id", "workspace_id"],
            [
                "document_pages.id",
                "document_pages.job_id",
                "document_pages.document_id",
                "document_pages.workspace_id",
            ],
            name="fk_document_chunks_first_page_id_document_pages",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "source_job_id", "chunk_profile", "sequence", name="uq_document_chunks_sequence"
        ),
        UniqueConstraint(
            "id", "source_job_id", "document_id", "workspace_id", name="uq_document_chunks_id_job"
        ),
        CheckConstraint(f"kind IN ({_in(ChunkKind)})", name="kind_valid"),
        Index("ix_document_chunks_document_id", "document_id"),
        Index("ix_document_chunks_first_page_id", "first_page_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)  # chunk_id()
    workspace_id: Mapped[uuid.UUID] = _ref()
    document_id: Mapped[uuid.UUID] = _ref()
    source_job_id: Mapped[uuid.UUID] = _ref()
    first_page_id: Mapped[uuid.UUID] = _ref()
    chunk_profile: Mapped[str] = mapped_column(String(32), nullable=False)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    page_start: Mapped[int] = mapped_column(Integer, nullable=False)
    page_end: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    section_path: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    token_count: Mapped[int] = mapped_column(Integer, nullable=False)
    content_sha256: Mapped[bytes] = mapped_column(LargeBinary(32), nullable=False)
    # Written by PostgreSQL and only used inside queries, so never loaded.
    search_vector: Mapped[str | None] = mapped_column(
        TSVECTOR,
        Computed(SEARCH_VECTOR, persisted=True),
        deferred=True,
        deferred_raiseload=True,
    )
    created_at: Mapped[datetime] = created_at_col()


class DocumentChunkSource(Base):
    """Which extracted element a chunk came from, and which table rows (0-based, inclusive).
    The page is the element's page: join it, it is not copied here."""

    __tablename__ = "document_chunk_sources"
    __table_args__ = (
        UniqueConstraint("chunk_id", "element_id", name="uq_document_chunk_sources_element"),
        ForeignKeyConstraint(
            ["chunk_id", "source_job_id", "document_id", "workspace_id"],
            [
                "document_chunks.id",
                "document_chunks.source_job_id",
                "document_chunks.document_id",
                "document_chunks.workspace_id",
            ],
            name="fk_document_chunk_sources_chunk_id_document_chunks",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["element_id", "source_job_id", "document_id", "workspace_id"],
            [
                "document_elements.id",
                "document_elements.job_id",
                "document_elements.document_id",
                "document_elements.workspace_id",
            ],
            name="fk_document_chunk_sources_element_id_document_elements",
            ondelete="CASCADE",
        ),
        Index("ix_document_chunk_sources_element_id", "element_id"),
    )

    chunk_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    ordinal: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    element_id: Mapped[uuid.UUID] = _ref()
    source_job_id: Mapped[uuid.UUID] = _ref()
    document_id: Mapped[uuid.UUID] = _ref()
    workspace_id: Mapped[uuid.UUID] = _ref()
    row_start: Mapped[int | None] = mapped_column(Integer)
    row_end: Mapped[int | None] = mapped_column(Integer)
