"""Usage of question answering. Never the question, the answer or a document id.

No role reads the table directly: see migration 0009 and ``repositories/ask.py``.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, String
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, created_at_col


class AskRequest(Base):
    __tablename__ = "ask_requests"
    __table_args__ = (
        CheckConstraint(
            "(status = 'active' AND outcome IS NULL AND settled_at IS NULL) OR "
            "(status = 'settled' AND outcome IS NOT NULL AND settled_at IS NOT NULL)",
            name="status_valid",
        ),
        CheckConstraint("outcome ~ '^[a-z][a-z0-9_]{0,47}$'", name="outcome_valid"),
        CheckConstraint(
            "reserved_tokens > 0 AND input_tokens >= 0 AND output_tokens >= 0 AND latency_ms >= 0 "
            "AND (input_tokens IS NULL) = (output_tokens IS NULL)",
            name="numbers_valid",
        ),
        Index("ix_ask_requests_workspace_id_created_at", "workspace_id", "created_at"),
        Index("ix_ask_requests_user_id_created_at", "user_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    outcome: Mapped[str | None] = mapped_column(String(48))
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    model_id: Mapped[str] = mapped_column(String(64), nullable=False)
    prompt_version: Mapped[str] = mapped_column(String(32), nullable=False)
    reserved_tokens: Mapped[int] = mapped_column(Integer, nullable=False)
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = created_at_col()
    settled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
