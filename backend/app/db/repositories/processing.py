"""Processing queries, for two different callers.

API functions run inside ``tenant_transaction`` as the app role. Worker functions run inside
``lease_transaction`` as the worker role: the database rejects anything outside the leased
job, and these functions raise ``LeaseLostError`` instead of ignoring a refused write.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from sqlalchemy import func, insert, select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    Document,
    DocumentElement,
    DocumentPage,
    DocumentStatus,
    ElementKind,
    JobStatus,
    PageStatus,
    PageWarning,
    ProcessingJob,
)

_INSUFFICIENT_PRIVILEGE = "42501"  # raised when a row violates an RLS policy


class LeaseLostError(Exception):
    """This worker no longer owns the job. Stop immediately; nothing was written."""


@dataclass(frozen=True)
class ClaimedJob:
    job_id: uuid.UUID
    document_id: uuid.UUID
    workspace_id: uuid.UUID
    attempt: int
    page_count: int | None


@dataclass(frozen=True)
class ElementData:
    kind: ElementKind
    text: str = ""
    heading_level: int | None = None
    data: dict[str, Any] | None = None
    bbox: Sequence[float] | None = None
    confidence: float | None = None


@dataclass(frozen=True)
class PageData:
    page_number: int
    status: PageStatus
    elements: Sequence[ElementData] = field(default_factory=tuple)
    image_width: int | None = None
    image_height: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    error_code: str | None = None
    warnings: Sequence[PageWarning] = ()


# ---------------------------------------------------------------- API (app role) ------


async def active_job(session: AsyncSession, document_id: uuid.UUID) -> ProcessingJob | None:
    return (
        await session.execute(
            select(ProcessingJob).where(
                ProcessingJob.document_id == document_id,
                ProcessingJob.status.in_((JobStatus.QUEUED, JobStatus.PROCESSING)),
            )
        )
    ).scalar_one_or_none()


async def enqueue(
    session: AsyncSession, document: Document, requested_by: uuid.UUID
) -> tuple[ProcessingJob, bool]:
    """Queue a job, or return the active one: ``(job, created)``.

    ``document`` must have been loaded ``FOR UPDATE`` in this transaction; that lock
    serialises concurrent requests (the partial unique index is the backstop).
    """
    existing = await active_job(session, document.id)
    if existing is not None:
        return existing, False
    job_id = uuid.uuid4()
    await session.execute(
        insert(ProcessingJob).values(
            id=job_id,
            document_id=document.id,
            workspace_id=document.workspace_id,
            requested_by=requested_by,
        )
    )
    document.status = DocumentStatus.QUEUED.value
    await session.flush()
    job = (
        await session.execute(select(ProcessingJob).where(ProcessingJob.id == job_id))
    ).scalar_one()
    return job, True


async def pages_requested_since(
    session: AsyncSession, workspace_id: uuid.UUID, since: datetime
) -> tuple[int, datetime | None]:
    """Pages of every job queued in the workspace, cancelled and deleted ones included."""
    row = (
        await session.execute(
            select(
                func.coalesce(func.sum(Document.page_count), 0), func.min(ProcessingJob.created_at)
            )
            .join(Document, Document.id == ProcessingJob.document_id)
            .where(ProcessingJob.workspace_id == workspace_id, ProcessingJob.created_at > since)
        )
    ).one()
    return int(row[0]), row[1]


@dataclass(frozen=True)
class Progress:
    done: int = 0
    failed: int = 0
    unreadable: int = 0
    with_warnings: int = 0


async def latest_job(
    session: AsyncSession, document_id: uuid.UUID, status: JobStatus | None = None
) -> ProcessingJob | None:
    stmt = select(ProcessingJob).where(ProcessingJob.document_id == document_id)
    if status is not None:
        stmt = stmt.where(ProcessingJob.status == status)
    stmt = stmt.order_by(ProcessingJob.created_at.desc(), ProcessingJob.id.desc()).limit(1)
    return (await session.execute(stmt)).scalar_one_or_none()


async def progress(session: AsyncSession, job_id: uuid.UUID) -> Progress:
    status = DocumentPage.status
    row = await session.execute(
        select(
            func.count().filter(status != PageStatus.FAILED),
            func.count().filter(status == PageStatus.FAILED),
            func.count().filter(status == PageStatus.UNREADABLE),
            func.count().filter(func.cardinality(DocumentPage.warnings) > 0),
        ).where(DocumentPage.job_id == job_id)
    )
    return Progress(*row.one())


async def list_pages(
    session: AsyncSession, job_id: uuid.UUID, after: int, limit: int
) -> Sequence[DocumentPage]:
    rows = await session.execute(
        select(DocumentPage)
        .where(DocumentPage.job_id == job_id, DocumentPage.page_number > after)
        .order_by(DocumentPage.page_number)
        .limit(limit)
    )
    return rows.scalars().all()


async def page_with_elements(
    session: AsyncSession, job_id: uuid.UUID, number: int
) -> tuple[DocumentPage, Sequence[DocumentElement]] | None:
    page = (
        await session.execute(
            select(DocumentPage).where(
                DocumentPage.job_id == job_id, DocumentPage.page_number == number
            )
        )
    ).scalar_one_or_none()
    if page is None:
        return None
    elements = await session.execute(
        select(DocumentElement)
        .where(DocumentElement.page_id == page.id)
        .order_by(DocumentElement.position)
    )
    return page, elements.scalars().all()


async def cancel(session: AsyncSession, document_id: uuid.UUID) -> uuid.UUID | None:
    """Cancel the active job. Its worker loses the lease at once. None: nothing to cancel."""
    return (
        await session.execute(select(func.app_cancel_processing(document_id)))
    ).scalar_one_or_none()


# ---------------------------------------------------------------- worker role ----------


async def claim(
    session: AsyncSession,
    *,
    worker_id: str,
    token: str,
    lease_s: int,
    provider: str,
    model_revision: str | None,
    pipeline_version: str,
) -> ClaimedJob | None:
    """Claim one due job. ``token`` must be fresh, from ``secrets.token_urlsafe(32)``."""
    row = (
        await session.execute(
            text("SELECT * FROM worker_claim_job(:worker, :token, :lease, :provider, :rev, :ver)"),
            {
                "worker": worker_id,
                "token": token,
                "lease": lease_s,
                "provider": provider,
                "rev": model_revision,
                "ver": pipeline_version,
            },
        )
    ).one_or_none()
    return ClaimedJob(*row) if row else None


async def heartbeat(session: AsyncSession, lease_s: int) -> None:
    if not (await session.execute(select(func.worker_heartbeat(lease_s)))).scalar_one():
        raise LeaseLostError


async def finish(
    session: AsyncSession,
    outcome: Literal["completed", "retry", "failed"],
    error_code: str | None = None,
) -> JobStatus:
    status = (await session.execute(select(func.worker_finish_job(outcome, error_code)))).scalar()
    if status is None:
        raise LeaseLostError
    return JobStatus(status)


async def finished_pages(session: AsyncSession, job: ClaimedJob) -> set[int]:
    """Pages an earlier attempt already saved: a retry skips them."""
    rows = await session.execute(
        select(DocumentPage.page_number).where(
            DocumentPage.job_id == job.job_id, DocumentPage.status != PageStatus.FAILED
        )
    )
    return set(rows.scalars())


async def save_page(session: AsyncSession, job: ClaimedJob, page: PageData) -> bool:
    """Save one page with its elements. A failed page may be replaced; a finished one never:
    returns False, changing nothing, when the page is already finished."""
    if page.elements and page.status is not PageStatus.COMPLETED:
        raise ValueError("only a completed page can have elements")
    ids = {
        "job_id": job.job_id,
        "document_id": job.document_id,
        "workspace_id": job.workspace_id,
    }
    values = {
        "status": page.status.value,
        "image_width": page.image_width,
        "image_height": page.image_height,
        "input_tokens": page.input_tokens,
        "output_tokens": page.output_tokens,
        "error_code": page.error_code,
        "warnings": [w.value for w in page.warnings],
    }
    try:
        # Not an upsert: Postgres checks the UPDATE policy on the conflicting row first, which
        # would make a finished page look like a lost lease.
        existing = (
            await session.execute(
                select(DocumentPage.id, DocumentPage.status).where(
                    DocumentPage.job_id == job.job_id,
                    DocumentPage.page_number == page.page_number,
                )
            )
        ).one_or_none()
        if existing is None:
            page_id = uuid.uuid4()
            await session.execute(
                insert(DocumentPage).values(
                    id=page_id, page_number=page.page_number, **ids, **values
                )
            )
        elif existing.status != PageStatus.FAILED:
            return False
        else:
            page_id = existing.id
            replaced = await session.execute(
                update(DocumentPage)
                .where(DocumentPage.id == page_id)
                .values(**values, updated_at=func.clock_timestamp())
                .returning(DocumentPage.id)
            )
            if replaced.scalar() is None:  # the lease expired since the read above
                raise LeaseLostError
        if page.elements:
            await session.execute(
                insert(DocumentElement),
                [
                    {
                        "id": uuid.uuid4(),
                        "page_id": page_id,
                        "position": position,
                        "kind": e.kind.value,
                        "heading_level": e.heading_level,
                        "text": e.text,
                        "data": e.data,
                        "bbox": list(e.bbox) if e.bbox is not None else None,
                        "confidence": e.confidence,
                        **ids,
                    }
                    for position, e in enumerate(page.elements)
                ],
            )
    except DBAPIError as exc:
        if getattr(exc.orig, "sqlstate", None) == _INSUFFICIENT_PRIVILEGE:
            raise LeaseLostError from None
        raise
    return True
