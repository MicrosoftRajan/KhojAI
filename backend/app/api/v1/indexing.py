"""Index status and re-indexing of a document. 404 for non-members, 403 for viewers who write."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, status

from app.api.v1.processing import CallerDep
from app.core.security import IndexingServiceDep
from app.dependencies import DbSessionDep
from app.schemas.indexing import IndexOut

router = APIRouter(prefix="/documents/{document_id}/index", tags=["indexing"])


@router.get("", response_model=IndexOut)
async def get_index_status(
    document_id: uuid.UUID, caller: CallerDep, session: DbSessionDep, service: IndexingServiceDep
) -> IndexOut:
    return IndexOut.of(document_id, await service.status(session, caller, document_id))


@router.post("", status_code=status.HTTP_202_ACCEPTED, response_model=IndexOut)
async def request_indexing(
    document_id: uuid.UUID, caller: CallerDep, session: DbSessionDep, service: IndexingServiceDep
) -> IndexOut:
    return IndexOut.of(document_id, await service.request(session, caller, document_id))
