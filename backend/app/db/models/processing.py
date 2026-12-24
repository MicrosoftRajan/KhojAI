"""Processing jobs, their attempts, and the structured content they extract.

Access rules live in the database (migration 0005): the app role cannot change job state
directly, and the worker role reaches only the job whose live lease it holds.
"""

from __future__ import annotations

import enum
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Float,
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
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, created_at_col, updated_at_col, uuid_pk


class JobStatus(enum.StrEnum):
    QUEUED = "queued"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class PageStatus(enum.StrEnum):
    COMPLETED = "completed"
    UNREADABLE = "unreadable"  # the provider said it cannot read the page: a result, not an error
    FAILED = "failed"


class PageWarning(enum.StrEnum):
    """Why the content of a finished page may be incomplete or wrong."""

    SUBSTITUTED_FONTS = "substituted_fonts"
    UNREADABLE_IMAGES = "unreadable_images"
    TABLES_AS_TEXT = "tables_as_text"


class ElementKind(enum.StrEnum):
    HEADING = "heading"
    PARAGRAPH = "paragraph"
    LIST_ITEM = "list_item"
    TABLE = "table"
    CHART = "chart"
    FIGURE = "figure"
    CAPTION = "caption"
    FORMULA = "formula"
    OTHER = "other"


_ACTIVE = text("status IN ('queued', 'processing')")


def _in(values: type[enum.StrEnum]) -> str:
    return ", ".join(f"'{v.value}'" for v in values)  # static constants only


def _ref() -> Mapped[uuid.UUID]:
    return mapped_column(UUID(as_uuid=True), nullable=False)


def _ts() -> Mapped[datetime | None]:
    return mapped_column(DateTime(timezone=True))


class ProcessingJob(Base):
    __tablename__ = "processing_jobs"
    __table_args__ = (
        ForeignKeyConstraint(
            ["document_id", "workspace_id"],
            ["documents.id", "documents.workspace_id"],
            name="fk_processing_jobs_document_id_documents",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "id", "document_id", "workspace_id", name="uq_processing_jobs_id_document_workspace"
        ),
        UniqueConstraint("lease_token_hash", name="uq_processing_jobs_lease_token_hash"),
        CheckConstraint(f"status IN ({_in(JobStatus)})", name="status_valid"),
        Index(
            "uq_processing_jobs_document_id_active",
            "document_id",
            unique=True,
            postgresql_where=_ACTIVE,
        ),
        Index("ix_processing_jobs_due", "run_after", "created_at", postgresql_where=_ACTIVE),
        Index("ix_processing_jobs_document_id_created_at", "document_id", "created_at"),
        Index("ix_processing_jobs_workspace_id_created_at", "workspace_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    document_id: Mapped[uuid.UUID] = _ref()
    workspace_id: Mapped[uuid.UUID] = _ref()
    requested_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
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
    error_code: Mapped[str | None] = mapped_column(String(48))
    created_at: Mapped[datetime] = created_at_col()
    updated_at: Mapped[datetime] = updated_at_col()
    started_at: Mapped[datetime | None] = _ts()
    finished_at: Mapped[datetime | None] = _ts()


class ProcessingAttempt(Base):
    __tablename__ = "processing_attempts"
    __table_args__ = (
        ForeignKeyConstraint(
            ["job_id", "document_id", "workspace_id"],
            ["processing_jobs.id", "processing_jobs.document_id", "processing_jobs.workspace_id"],
            name="fk_processing_attempts_job_id_processing_jobs",
            ondelete="CASCADE",
        ),
        UniqueConstraint("job_id", "attempt_no", name="uq_processing_attempts_job_id_attempt_no"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    job_id: Mapped[uuid.UUID] = _ref()
    document_id: Mapped[uuid.UUID] = _ref()
    workspace_id: Mapped[uuid.UUID] = _ref()
    attempt_no: Mapped[int] = mapped_column(Integer, nullable=False)
    worker_id: Mapped[str] = mapped_column(
        String(64), nullable=False, deferred=True, deferred_raiseload=True
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    model_revision: Mapped[str | None] = mapped_column(String(64))
    pipeline_version: Mapped[str] = mapped_column(String(32), nullable=False)
    outcome: Mapped[str | None] = mapped_column(String(16))
    error_code: Mapped[str | None] = mapped_column(String(48))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = _ts()


class DocumentPage(Base):
    """One extracted page. ``page_number`` is the 1-based page of the original PDF."""

    __tablename__ = "document_pages"
    __table_args__ = (
        ForeignKeyConstraint(
            ["job_id", "document_id", "workspace_id"],
            ["processing_jobs.id", "processing_jobs.document_id", "processing_jobs.workspace_id"],
            name="fk_document_pages_job_id_processing_jobs",
            ondelete="CASCADE",
        ),
        UniqueConstraint("job_id", "page_number", name="uq_document_pages_job_id_page_number"),
        UniqueConstraint(
            "id", "job_id", "document_id", "workspace_id", name="uq_document_pages_id_job"
        ),
        CheckConstraint(f"status IN ({_in(PageStatus)})", name="status_valid"),
        CheckConstraint(
            f"warnings <@ ARRAY[{_in(PageWarning)}]::varchar[] AND cardinality(warnings) <= 3",
            name="warnings_valid",
        ),
        Index("ix_document_pages_document_id", "document_id"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    job_id: Mapped[uuid.UUID] = _ref()
    document_id: Mapped[uuid.UUID] = _ref()
    workspace_id: Mapped[uuid.UUID] = _ref()
    page_number: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    image_width: Mapped[int | None] = mapped_column(Integer)
    image_height: Mapped[int | None] = mapped_column(Integer)
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    error_code: Mapped[str | None] = mapped_column(String(48))
    warnings: Mapped[list[str]] = mapped_column(
        ARRAY(String(32)), nullable=False, server_default=text("'{}'")
    )
    created_at: Mapped[datetime] = created_at_col()
    updated_at: Mapped[datetime] = updated_at_col()


class DocumentElement(Base):
    """One block of a page in reading order. All content is untrusted document text."""

    __tablename__ = "document_elements"
    __table_args__ = (
        ForeignKeyConstraint(
            ["page_id", "job_id", "document_id", "workspace_id"],
            [
                "document_pages.id",
                "document_pages.job_id",
                "document_pages.document_id",
                "document_pages.workspace_id",
            ],
            name="fk_document_elements_page_id_document_pages",
            ondelete="CASCADE",
        ),
        UniqueConstraint("page_id", "position", name="uq_document_elements_page_id_position"),
        # Referenced by document_chunk_sources.
        UniqueConstraint(
            "id", "job_id", "document_id", "workspace_id", name="uq_document_elements_id_job"
        ),
        CheckConstraint(f"kind IN ({_in(ElementKind)})", name="kind_valid"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    page_id: Mapped[uuid.UUID] = _ref()
    job_id: Mapped[uuid.UUID] = _ref()
    document_id: Mapped[uuid.UUID] = _ref()
    workspace_id: Mapped[uuid.UUID] = _ref()
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    heading_level: Mapped[int | None] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    data: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    # [x0, y0, x1, y1] as fractions of the page. Only if the provider supplies them.
    bbox: Mapped[list[float] | None] = mapped_column(ARRAY(Float))
    confidence: Mapped[float | None] = mapped_column(Float)
