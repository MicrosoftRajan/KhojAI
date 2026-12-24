"""Documents (metadata only: file bytes live in the storage backend) and their audit log."""

from __future__ import annotations

import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, created_at_col, updated_at_col, uuid_pk


class DocumentStatus(enum.StrEnum):
    """Full lifecycle. Phase 3 implements only UPLOADED -> DELETING -> DELETED; the
    processing states are reserved for later phases (nothing pretends to process)."""

    UPLOADED = "uploaded"
    QUEUED = "queued"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"
    DELETING = "deleting"
    DELETED = "deleted"


DOCUMENT_STATUSES = tuple(s.value for s in DocumentStatus)
ALLOWED_MIME_TYPES = ("application/pdf",)

DOCUMENT_EVENT_KINDS = (
    "upload_attempt",
    "upload_ok",
    "upload_rejected",
    "upload_throttled",
    "access_denied",
    "delete",
    "delete_storage_failed",
    "purged",
    "process_requested",
    "process_throttled",
    "process_cancelled",
    "index_requested",
    "index_throttled",
)


def _in(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{v}'" for v in values)  # static constants only


class Document(Base):
    __tablename__ = "documents"
    __table_args__ = (
        CheckConstraint(f"status IN ({_in(DOCUMENT_STATUSES)})", name="status_valid"),
        CheckConstraint(f"mime_type IN ({_in(ALLOWED_MIME_TYPES)})", name="mime_type_allowed"),
        CheckConstraint("size_bytes > 0", name="size_positive"),
        CheckConstraint("octet_length(sha256) = 32", name="sha256_length"),
        CheckConstraint("page_count IS NULL OR page_count >= 1", name="page_count_positive"),
        CheckConstraint("char_length(display_name) BETWEEN 1 AND 255", name="display_name_length"),
        # A tombstone always carries its deletion time, and only tombstones do.
        CheckConstraint(
            "(status IN ('deleting', 'deleted')) = (deleted_at IS NOT NULL)",
            name="deleted_consistency",
        ),
        UniqueConstraint("storage_key", name="uq_documents_storage_key"),
        # Referenced by processing_jobs so a job can never name another workspace.
        UniqueConstraint("id", "workspace_id", name="uq_documents_id_workspace_id"),
        # One live copy of identical bytes per workspace (also closes the concurrent
        # duplicate-upload race at the database).
        Index(
            "uq_documents_workspace_id_sha256_live",
            "workspace_id",
            "sha256",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
        Index("ix_documents_workspace_id_created_at_id", "workspace_id", "created_at", "id"),
        Index("ix_documents_uploaded_by", "uploaded_by"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("workspaces.id", ondelete="RESTRICT"), nullable=False
    )
    uploaded_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    display_name: Mapped[str] = mapped_column(String(255), nullable=False)
    storage_key: Mapped[str] = mapped_column(String(128), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(64), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    sha256: Mapped[bytes] = mapped_column(LargeBinary(32), nullable=False)
    page_count: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime] = created_at_col()
    updated_at: Mapped[datetime] = updated_at_col()
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DocumentEvent(Base):
    """Append-only for the app role. Ids only: never filenames or content."""

    __tablename__ = "document_events"
    __table_args__ = (
        CheckConstraint(f"kind IN ({_in(DOCUMENT_EVENT_KINDS)})", name="kind_valid"),
        Index("ix_document_events_user_id_kind_created_at", "user_id", "kind", "created_at"),
        Index("ix_document_events_workspace_id_created_at", "workspace_id", "created_at"),
        Index("ix_document_events_document_id", "document_id"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    # No FKs: the audit trail must survive document purges and user deletion.
    workspace_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    document_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    ip_hmac: Mapped[bytes | None] = mapped_column(LargeBinary(32))
    reason: Mapped[str | None] = mapped_column(String(48))
    created_at: Mapped[datetime] = created_at_col()
