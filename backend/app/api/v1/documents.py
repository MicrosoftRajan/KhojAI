"""Document endpoints. Authorization is resolved server-side before any body byte is read:
non-members get 404, viewers get 403 on writes, and cross-workspace document ids are
indistinguishable from missing ones (404)."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Header, Query, Request, Response, status

from app.core.security import (
    CurrentPrincipal,
    DocEditorCtx,
    DocumentServiceDep,
    DocViewerCtx,
    IpHmacDep,
)
from app.dependencies import DbSessionDep
from app.schemas.document import DocumentOut, DocumentPage
from app.services.documents.service import UploadRequest

router = APIRouter(prefix="/documents", tags=["documents"])


def _content_length(raw: str | None) -> int | None:
    if raw is None:
        return None
    try:
        value = int(raw)
    except ValueError:
        return None  # malformed values are rejected by the body-size middleware first
    return value if value >= 0 else None


@router.post("/upload", status_code=status.HTTP_201_CREATED, response_model=DocumentOut)
async def upload_document(
    request: Request,
    ctx: DocEditorCtx,
    principal: CurrentPrincipal,
    session: DbSessionDep,
    service: DocumentServiceDep,
    ip_hmac: IpHmacDep,
    content_type: Annotated[str | None, Header(max_length=200)] = None,
    content_length: Annotated[str | None, Header(max_length=20)] = None,
    x_patramiq_filename: Annotated[str | None, Header(max_length=1024)] = None,
) -> DocumentOut:
    """Raw-body upload: ``Content-Type: application/pdf``, optional percent-encoded
    ``X-PatramIQ-Filename``. The body is streamed, never buffered whole."""
    document = await service.upload(
        session,
        UploadRequest(
            workspace_id=ctx.workspace.id,
            user_id=principal.user_id,
            filename=x_patramiq_filename,
            content_type=content_type,
            content_length=_content_length(content_length),
            ip_hmac=ip_hmac,
            body=request.stream(),
        ),
    )
    return DocumentOut.of(document)


@router.get("", response_model=DocumentPage)
async def list_documents(
    ctx: DocViewerCtx,
    principal: CurrentPrincipal,
    session: DbSessionDep,
    service: DocumentServiceDep,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
) -> DocumentPage:
    items, next_cursor = await service.list_documents(
        session, principal.user_id, ctx.workspace.id, limit, cursor
    )
    return DocumentPage(items=[DocumentOut.of(d) for d in items], next_cursor=next_cursor)


@router.get("/{document_id}", response_model=DocumentOut)
async def get_document(
    document_id: uuid.UUID,
    principal: CurrentPrincipal,
    session: DbSessionDep,
    service: DocumentServiceDep,
    ip_hmac: IpHmacDep,
) -> DocumentOut:
    return DocumentOut.of(await service.get(session, principal.user_id, document_id, ip_hmac))


@router.delete("/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_document(
    document_id: uuid.UUID,
    principal: CurrentPrincipal,
    session: DbSessionDep,
    service: DocumentServiceDep,
    ip_hmac: IpHmacDep,
) -> Response:
    await service.delete(session, principal.user_id, document_id, ip_hmac)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
