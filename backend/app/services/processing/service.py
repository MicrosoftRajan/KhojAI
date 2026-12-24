"""Processing use cases for the API: request, status, cancel, read extracted pages.

Authorization is ``DocumentService.get`` (audited, 404 for non-members, 403 for viewers who
write); every query then runs under RLS as well.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.core.exceptions import ConflictError, NotFoundError, RateLimitedError
from app.db.models import (
    DocumentElement,
    DocumentPage,
    DocumentStatus,
    JobStatus,
    ProcessingJob,
    WorkspaceRole,
)
from app.db.repositories import documents as doc_repo
from app.db.repositories import processing as repo
from app.db.tenancy import tenant_transaction
from app.services.auth import throttle
from app.services.documents.service import DocumentService

logger = logging.getLogger(__name__)

_HOUR_S = 3600
_DAY_S = 24 * 3600


class AlreadyProcessedError(ConflictError):
    code = "already_processed"
    message = "This document is already processed. Use force=true to process it again."


class NotProcessedError(ConflictError):
    code = "not_processed"
    message = "This document has no extracted pages yet."


class NothingToCancelError(ConflictError):
    code = "nothing_to_cancel"
    message = "No processing is queued or running for this document."


@dataclass(frozen=True)
class Caller:
    user_id: uuid.UUID
    ip_hmac: bytes | None


@dataclass(frozen=True)
class JobView:
    document_id: uuid.UUID
    page_count: int | None
    job: ProcessingJob | None
    progress: repo.Progress


class ProcessingService:
    def __init__(self, settings: Settings, documents: DocumentService) -> None:
        self._settings = settings
        self._documents = documents

    async def request(
        self, session: AsyncSession, caller: Caller, document_id: uuid.UUID, *, force: bool
    ) -> JobView:
        """Queue the document, or return its active job. Limits and queueing share one
        transaction, so parallel requests cannot exceed a limit."""
        authorised = await self._documents.get(
            session, caller.user_id, document_id, caller.ip_hmac, WorkspaceRole.EDITOR
        )
        retry: int | None = None
        reason: str | None = None
        async with tenant_transaction(session, caller.user_id):
            await throttle.lock(session, throttle.LockNamespace.PROCESS_USER, caller.user_id.bytes)
            await throttle.lock(
                session, throttle.LockNamespace.PROCESS_WORKSPACE, authorised.workspace_id.bytes
            )
            found = await doc_repo.get_visible(
                session, document_id, caller.user_id, for_update=True
            )
            if found is None or not found[1].at_least(WorkspaceRole.EDITOR):
                raise NotFoundError  # deleted, or access removed, since the check above
            document = found[0]
            active = await repo.active_job(session, document_id)
            if active is not None:
                return JobView(
                    document_id,
                    document.page_count,
                    active,
                    await repo.progress(session, active.id),
                )
            if document.status == DocumentStatus.COMPLETED and not force:
                raise AlreadyProcessedError

            now = await throttle.db_now(session)
            count, oldest = await doc_repo.count_user_events_since(
                session, caller.user_id, "process_requested", now - timedelta(seconds=_HOUR_S)
            )
            pages, first = await repo.pages_requested_since(
                session, document.workspace_id, now - timedelta(seconds=_DAY_S)
            )
            if count >= self._settings.process_max_per_hour:
                retry, reason = throttle.window_remaining(oldest, _HOUR_S, now), "user_hourly"
            elif pages + (document.page_count or 0) > self._settings.process_max_pages_per_day:
                retry, reason = throttle.window_remaining(first, _DAY_S, now), "workspace_pages"
            else:
                job, _ = await repo.enqueue(session, document, caller.user_id)
            await doc_repo.record_event(
                session,
                "process_requested" if retry is None else "process_throttled",
                user_id=caller.user_id,
                workspace_id=document.workspace_id,
                document_id=document_id,
                ip_hmac=caller.ip_hmac,
                reason=reason,
            )
        if retry is not None:
            raise RateLimitedError(retry)
        logger.info(
            "processing_requested",
            extra={"document_id": str(document_id), "job_id": str(job.id)},
        )
        return JobView(document_id, document.page_count, job, repo.Progress())

    async def status(
        self, session: AsyncSession, caller: Caller, document_id: uuid.UUID
    ) -> JobView:
        document = await self._documents.get(session, caller.user_id, document_id, caller.ip_hmac)
        async with tenant_transaction(session, caller.user_id):
            job = await repo.latest_job(session, document_id)
            progress = await repo.progress(session, job.id) if job else repo.Progress()
        return JobView(document_id, document.page_count, job, progress)

    async def cancel(
        self, session: AsyncSession, caller: Caller, document_id: uuid.UUID
    ) -> JobView:
        document = await self._documents.get(
            session, caller.user_id, document_id, caller.ip_hmac, WorkspaceRole.EDITOR
        )
        async with tenant_transaction(session, caller.user_id):
            cancelled = await repo.cancel(session, document_id)
            if cancelled is not None:
                await doc_repo.record_event(
                    session,
                    "process_cancelled",
                    user_id=caller.user_id,
                    workspace_id=document.workspace_id,
                    document_id=document_id,
                    ip_hmac=caller.ip_hmac,
                )
        if cancelled is None:
            raise NothingToCancelError
        logger.info("processing_cancelled", extra={"job_id": str(cancelled)})
        return await self.status(session, caller, document_id)

    async def pages(
        self,
        session: AsyncSession,
        caller: Caller,
        document_id: uuid.UUID,
        after: int,
        limit: int,
    ) -> tuple[Sequence[DocumentPage], int | None]:
        """Pages of the last completed extraction, also while a newer one is running."""
        await self._documents.get(session, caller.user_id, document_id, caller.ip_hmac)
        async with tenant_transaction(session, caller.user_id):
            job = await repo.latest_job(session, document_id, JobStatus.COMPLETED)
            if job is None:
                raise NotProcessedError
            items = await repo.list_pages(session, job.id, after, limit + 1)
        more = len(items) > limit
        items = items[:limit]
        return items, items[-1].page_number if more else None

    async def page(
        self, session: AsyncSession, caller: Caller, document_id: uuid.UUID, number: int
    ) -> tuple[DocumentPage, Sequence[DocumentElement]]:
        await self._documents.get(session, caller.user_id, document_id, caller.ip_hmac)
        async with tenant_transaction(session, caller.user_id):
            job = await repo.latest_job(session, document_id, JobStatus.COMPLETED)
            if job is None:
                raise NotProcessedError
            found = await repo.page_with_elements(session, job.id, number)
        if found is None:
            raise NotFoundError
        return found
