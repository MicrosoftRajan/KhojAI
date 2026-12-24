"""Index status. No chunk text, vectors, model names or space configuration."""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel

from app.db.models import EmbeddingJob, JobStatus


class IndexOut(BaseModel):
    document_id: uuid.UUID
    status: str  # not_started, queued, processing, completed, failed or cancelled
    chunk_count: int | None
    skipped_count: int | None  # malformed elements left out of the index
    attempt: int
    error_code: str | None
    requested_at: datetime | None
    finished_at: datetime | None
    next_attempt_at: datetime | None  # only while waiting to retry

    @classmethod
    def of(cls, document_id: uuid.UUID, job: EmbeddingJob | None) -> IndexOut:
        waiting = job is not None and job.status == JobStatus.QUEUED and job.attempts > 0
        return cls(
            document_id=document_id,
            status=job.status if job else "not_started",
            chunk_count=job.chunk_count if job else None,
            skipped_count=job.skipped_count if job else None,
            attempt=job.attempts if job else 0,
            error_code=job.error_code if job else None,
            requested_at=job.created_at if job else None,
            finished_at=job.finished_at if job else None,
            next_attempt_at=job.run_after if job and waiting else None,
        )
