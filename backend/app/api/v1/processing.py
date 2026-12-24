"""Document processing endpoints. Same rules as the other document routes: 404 for non-members
and unknown ids, 403 for viewers who write."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, status

from app.core.security import CurrentPrincipal, IpHmacDep, ProcessingServiceDep
from app.dependencies import DbSessionDep
from app.schemas.processing import ElementOut, PageDetail, PageList, PageOut, ProcessingOut
from app.services.processing.service import Caller

router = APIRouter(prefix="/documents/{document_id}", tags=["processing"])


def _caller(principal: CurrentPrincipal, ip_hmac: IpHmacDep) -> Caller:
    return Caller(principal.user_id, ip_hmac)


CallerDep = Annotated[Caller, Depends(_caller)]


@router.post("/process", status_code=status.HTTP_202_ACCEPTED, response_model=ProcessingOut)
async def request_processing(
    document_id: uuid.UUID,
    caller: CallerDep,
    session: DbSessionDep,
    service: ProcessingServiceDep,
    force: Annotated[bool, Query()] = False,
) -> ProcessingOut:
    """Extract the document's content. Returns the active job if there already is one."""
    return ProcessingOut.of(await service.request(session, caller, document_id, force=force))


@router.get("/processing", response_model=ProcessingOut)
async def get_processing(
    document_id: uuid.UUID, caller: CallerDep, session: DbSessionDep, service: ProcessingServiceDep
) -> ProcessingOut:
    return ProcessingOut.of(await service.status(session, caller, document_id))


@router.post(
    "/processing/cancel", status_code=status.HTTP_202_ACCEPTED, response_model=ProcessingOut
)
async def cancel_processing(
    document_id: uuid.UUID, caller: CallerDep, session: DbSessionDep, service: ProcessingServiceDep
) -> ProcessingOut:
    return ProcessingOut.of(await service.cancel(session, caller, document_id))


@router.get("/pages", response_model=PageList)
async def list_pages(
    document_id: uuid.UUID,
    caller: CallerDep,
    session: DbSessionDep,
    service: ProcessingServiceDep,
    after: Annotated[int, Query(ge=0, le=100_000)] = 0,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
) -> PageList:
    items, next_after = await service.pages(session, caller, document_id, after, limit)
    return PageList(items=[PageOut.of(p) for p in items], next_after=next_after)


@router.get("/pages/{number}", response_model=PageDetail)
async def get_page(
    document_id: uuid.UUID,
    number: Annotated[int, Path(ge=1, le=100_000)],
    caller: CallerDep,
    session: DbSessionDep,
    service: ProcessingServiceDep,
) -> PageDetail:
    page, elements = await service.page(session, caller, document_id, number)
    return PageDetail(
        **PageOut.of(page).model_dump(), elements=[ElementOut.of(e) for e in elements]
    )
