"""Authentication and authorization dependencies.

- ``CurrentPrincipal``: verifies the bearer JWT, then checks on every request that the
  session is still live and the user active (logout/reuse revoke access immediately).
- ``workspace_role(min_role)``: resolves the caller's membership from the database
  (never from the token). Non-members get 404; members below ``min_role`` get 403.
- ``require_csrf``: Origin allowlist + custom header for cookie-authenticated routes.
"""

from __future__ import annotations

import hmac
import uuid
from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import Depends, Path, Query, Request

from app.core.client_ip import client_ip, hmac_identifier, throttle_key
from app.core.exceptions import AuthenticationError, NotFoundError, PermissionDeniedError
from app.db.models import WorkspaceRole
from app.dependencies import DbSessionDep, SettingsDep
from app.services.auth.service import AuthService, Principal
from app.services.documents.service import DocumentService
from app.services.indexing.service import IndexingService
from app.services.processing.service import ProcessingService
from app.services.rag.service import AskService
from app.services.workspaces.service import WorkspaceContext, WorkspaceService

CSRF_HEADER = "X-PatramIQ-CSRF"
_MAX_AUTH_HEADER = 4096


class CsrfError(PermissionDeniedError):
    code = "csrf_failed"
    message = "Cross-site request rejected."


def get_auth_service(request: Request) -> AuthService:
    service: AuthService = request.app.state.auth_service
    return service


def get_workspace_service(request: Request) -> WorkspaceService:
    service: WorkspaceService = request.app.state.workspace_service
    return service


AuthServiceDep = Annotated[AuthService, Depends(get_auth_service)]
WorkspaceServiceDep = Annotated[WorkspaceService, Depends(get_workspace_service)]


async def get_current_principal(
    request: Request, session: DbSessionDep, auth: AuthServiceDep
) -> Principal:
    header = request.headers.get("authorization", "")
    if not header or len(header) > _MAX_AUTH_HEADER:
        raise AuthenticationError
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise AuthenticationError
    return await auth.authenticate(session, token.strip())


CurrentPrincipal = Annotated[Principal, Depends(get_current_principal)]


def workspace_role(min_role: WorkspaceRole) -> Callable[..., Awaitable[WorkspaceContext]]:
    async def _dependency(
        principal: CurrentPrincipal,
        session: DbSessionDep,
        service: WorkspaceServiceDep,
        workspace_id: Annotated[uuid.UUID, Path()],
    ) -> WorkspaceContext:
        ctx = await service.resolve(session, principal.user_id, workspace_id)
        if not ctx.role.at_least(min_role):
            raise PermissionDeniedError
        return ctx

    return _dependency


ViewerCtx = Annotated[WorkspaceContext, Depends(workspace_role(WorkspaceRole.VIEWER))]
OwnerCtx = Annotated[WorkspaceContext, Depends(workspace_role(WorkspaceRole.OWNER))]


def get_document_service(request: Request) -> DocumentService:
    service: DocumentService = request.app.state.document_service
    return service


DocumentServiceDep = Annotated[DocumentService, Depends(get_document_service)]


def get_processing_service(request: Request) -> ProcessingService:
    service: ProcessingService = request.app.state.processing_service
    return service


ProcessingServiceDep = Annotated[ProcessingService, Depends(get_processing_service)]


def get_indexing_service(request: Request) -> IndexingService:
    service: IndexingService = request.app.state.indexing_service
    return service


IndexingServiceDep = Annotated[IndexingService, Depends(get_indexing_service)]


def get_ask_service(request: Request) -> AskService:
    service: AskService = request.app.state.ask_service
    return service


AskServiceDep = Annotated[AskService, Depends(get_ask_service)]


def request_ip_hmac(request: Request, settings: SettingsDep) -> bytes:
    """Pseudonymised client IP for audit rows (never the raw address)."""
    return hmac_identifier(settings.identifier_key, "ip", throttle_key(client_ip(request)))


IpHmacDep = Annotated[bytes, Depends(request_ip_hmac)]


def document_workspace_role(
    min_role: WorkspaceRole,
) -> Callable[..., Awaitable[WorkspaceContext]]:
    """Like ``workspace_role`` but for ``?workspace_id=`` on document routes, and every
    authorization failure is audited (``access_denied``)."""

    async def _dependency(
        principal: CurrentPrincipal,
        session: DbSessionDep,
        service: WorkspaceServiceDep,
        documents: DocumentServiceDep,
        ip_hmac: IpHmacDep,
        workspace_id: Annotated[uuid.UUID, Query()],
    ) -> WorkspaceContext:
        try:
            ctx = await service.resolve(session, principal.user_id, workspace_id)
        except NotFoundError:
            await documents.record(
                session,
                "access_denied",
                user_id=principal.user_id,
                workspace_id=workspace_id,
                ip_hmac=ip_hmac,
                reason="not_member",
            )
            raise
        if not ctx.role.at_least(min_role):
            await documents.record(
                session,
                "access_denied",
                user_id=principal.user_id,
                workspace_id=workspace_id,
                ip_hmac=ip_hmac,
                reason="insufficient_role",
            )
            raise PermissionDeniedError
        return ctx

    return _dependency


DocViewerCtx = Annotated[WorkspaceContext, Depends(document_workspace_role(WorkspaceRole.VIEWER))]
DocEditorCtx = Annotated[WorkspaceContext, Depends(document_workspace_role(WorkspaceRole.EDITOR))]


def require_csrf(request: Request, settings: SettingsDep) -> None:
    """Defence in depth on top of SameSite=Strict for cookie-authenticated endpoints."""
    origin = request.headers.get("origin")
    if origin is None or origin not in settings.cors_allowed_origins:
        raise CsrfError
    if not hmac.compare_digest(request.headers.get(CSRF_HEADER, ""), "1"):
        raise CsrfError
