"""Processing API schemas. Responses whitelist fields: never lease or worker details, provider
names, storage keys or raw model output. ``text`` and ``data`` are untrusted document content:
clients must show them as text, never as HTML."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel

from app.db.models import DocumentElement, DocumentPage, JobStatus
from app.services.processing.service import JobView


class ProcessingOut(BaseModel):
    document_id: uuid.UUID
    status: str  # not_started, queued, processing, completed, failed or cancelled
    pages_total: int | None
    pages_done: int
    pages_failed: int
    pages_unreadable: int
    pages_with_warnings: int
    attempt: int
    max_attempts: int | None
    error_code: str | None
    requested_at: datetime | None
    started_at: datetime | None
    finished_at: datetime | None
    next_attempt_at: datetime | None  # only while waiting to retry

    @classmethod
    def of(cls, view: JobView) -> ProcessingOut:
        job, progress = view.job, view.progress
        waiting = job is not None and job.status == JobStatus.QUEUED and job.attempts > 0
        return cls(
            document_id=view.document_id,
            status=job.status if job else "not_started",
            pages_total=view.page_count,
            pages_done=progress.done,
            pages_failed=progress.failed,
            pages_unreadable=progress.unreadable,
            pages_with_warnings=progress.with_warnings,
            attempt=job.attempts if job else 0,
            max_attempts=job.max_attempts if job else None,
            error_code=job.error_code if job else None,
            requested_at=job.created_at if job else None,
            started_at=job.started_at if job else None,
            finished_at=job.finished_at if job else None,
            next_attempt_at=job.run_after if job and waiting else None,
        )


class PageOut(BaseModel):
    page_number: int
    status: str
    warnings: list[str]

    @classmethod
    def of(cls, page: DocumentPage) -> PageOut:
        return cls(page_number=page.page_number, status=page.status, warnings=page.warnings)


class PageList(BaseModel):
    items: list[PageOut]
    next_after: int | None  # pass as ``after`` for the next part


class ElementOut(BaseModel):
    id: uuid.UUID
    kind: str
    heading_level: int | None
    text: str
    data: dict[str, Any] | None
    bbox: list[float] | None

    @classmethod
    def of(cls, e: DocumentElement) -> ElementOut:
        return cls(
            id=e.id,
            kind=e.kind,
            heading_level=e.heading_level,
            text=e.text,
            data=e.data,
            bbox=e.bbox,
        )


class PageDetail(PageOut):
    elements: list[ElementOut]
