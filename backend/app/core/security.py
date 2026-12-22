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

from fastapi import Depends, Path, Request

from app.core.exceptions import AuthenticationError, PermissionDeniedError
from app.db.models import WorkspaceRole
from app.dependencies import DbSessionDep, SettingsDep
from app.services.auth.service import AuthService, Principal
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


def require_csrf(request: Request, settings: SettingsDep) -> None:
    """Defence in depth on top of SameSite=Strict for cookie-authenticated endpoints."""
    origin = request.headers.get("origin")
    if origin is None or origin not in settings.cors_allowed_origins:
        raise CsrfError
    if not hmac.compare_digest(request.headers.get(CSRF_HEADER, ""), "1"):
        raise CsrfError
