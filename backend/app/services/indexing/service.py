"""Indexing use cases for the API. Same authorization as processing: ``DocumentService.get``."""

from __future__ import annotations

import logging
import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.core.exceptions import NotFoundError, RateLimitedError, ServiceUnavailableError
from app.db.models import EmbeddingJob, WorkspaceRole
from app.db.repositories import documents as doc_repo
from app.db.repositories import indexing as repo
from app.db.repositories.indexing import IndexRequest
from app.db.tenancy import tenant_transaction
from app.services.auth import throttle
from app.services.documents.service import DocumentService
from app.services.processing.service import Caller, NotProcessedError

logger = logging.getLogger(__name__)

_HOUR_S = 3600


class IndexingUnavailableError(ServiceUnavailableError):
    code = "indexing_unavailable"
    message = "Search indexing is not set up."


class IndexingService:
    def __init__(self, settings: Settings, documents: DocumentService) -> None:
        self._settings = settings
        self._documents = documents

    async def status(
        self, session: AsyncSession, caller: Caller, document_id: uuid.UUID
    ) -> EmbeddingJob | None:
        await self._documents.get(session, caller.user_id, document_id, caller.ip_hmac)
        async with tenant_transaction(session, caller.user_id):
            return await repo.latest_job(session, document_id)

    async def request(
        self, session: AsyncSession, caller: Caller, document_id: uuid.UUID
    ) -> EmbeddingJob | None:
        """Queue indexing again, or return the active job. Normally it starts by itself when an
        extraction completes."""
        document = await self._documents.get(
            session, caller.user_id, document_id, caller.ip_hmac, WorkspaceRole.EDITOR
        )
        event: dict[str, Any] = {
            "user_id": caller.user_id,
            "workspace_id": document.workspace_id,
            "document_id": document_id,
            "ip_hmac": caller.ip_hmac,
        }
        try:
            async with tenant_transaction(session, caller.user_id):
                # One transaction, serialised per user: parallel requests cannot pass the limit.
                await throttle.lock(
                    session, throttle.LockNamespace.INDEX_USER, caller.user_id.bytes
                )
                result = await repo.request_indexing(session, document_id)
                if result is IndexRequest.NOT_FOUND:
                    raise NotFoundError
                if result is IndexRequest.NOT_EXTRACTED:
                    raise NotProcessedError
                if result is IndexRequest.NO_ACTIVE_SPACE:
                    raise IndexingUnavailableError
                if result is IndexRequest.QUEUED:
                    now = await throttle.db_now(session)
                    count, oldest = await doc_repo.count_user_events_since(
                        session, caller.user_id, "index_requested", now - timedelta(seconds=_HOUR_S)
                    )
                    if count >= self._settings.index_max_per_hour:
                        # Rolls the queued job back.
                        raise RateLimitedError(throttle.window_remaining(oldest, _HOUR_S, now))
                    await doc_repo.record_event(session, "index_requested", **event)
                job = await repo.latest_job(session, document_id)
        except RateLimitedError:
            await self._documents.record(session, "index_throttled", **event)
            raise
        logger.info("indexing_requested", extra={"document_id": str(document_id)})
        return job
