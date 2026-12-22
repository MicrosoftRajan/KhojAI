"""Workspace and membership endpoints. Authorization: ``ViewerCtx``/``OwnerCtx``
dependencies resolve membership server-side (404 for non-members, 403 for low roles)."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Query, Response, status

from app.core.security import CurrentPrincipal, OwnerCtx, ViewerCtx, WorkspaceServiceDep
from app.db.models import WorkspaceRole
from app.dependencies import DbSessionDep
from app.schemas.workspace import (
    MemberAdd,
    MemberOut,
    MemberUpdate,
    WorkspaceCreate,
    WorkspaceOut,
    WorkspacePage,
    WorkspaceUpdate,
)

router = APIRouter(prefix="/workspaces", tags=["workspaces"])


@router.post("", status_code=status.HTTP_201_CREATED, response_model=WorkspaceOut)
async def create_workspace(
    body: WorkspaceCreate,
    principal: CurrentPrincipal,
    session: DbSessionDep,
    service: WorkspaceServiceDep,
) -> WorkspaceOut:
    ws = await service.create(session, principal.user_id, body.name)
    return WorkspaceOut(id=ws.id, name=ws.name, role=WorkspaceRole.OWNER, created_at=ws.created_at)


@router.get("", response_model=WorkspacePage)
async def list_workspaces(
    principal: CurrentPrincipal,
    session: DbSessionDep,
    service: WorkspaceServiceDep,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
) -> WorkspacePage:
    items, next_cursor = await service.list_workspaces(session, principal.user_id, limit, cursor)
    return WorkspacePage(
        items=[
            WorkspaceOut(id=ws.id, name=ws.name, role=role, created_at=ws.created_at)
            for ws, role in items
        ],
        next_cursor=next_cursor,
    )


@router.get("/{workspace_id}", response_model=WorkspaceOut)
async def get_workspace(ctx: ViewerCtx) -> WorkspaceOut:
    ws = ctx.workspace
    return WorkspaceOut(id=ws.id, name=ws.name, role=ctx.role, created_at=ws.created_at)


@router.patch("/{workspace_id}", response_model=WorkspaceOut)
async def rename_workspace(
    body: WorkspaceUpdate,
    ctx: OwnerCtx,
    principal: CurrentPrincipal,
    session: DbSessionDep,
    service: WorkspaceServiceDep,
) -> WorkspaceOut:
    updated = await service.rename(session, principal.user_id, ctx.workspace.id, body.name)
    ws = updated.workspace
    return WorkspaceOut(id=ws.id, name=ws.name, role=updated.role, created_at=ws.created_at)


@router.get("/{workspace_id}/members", response_model=list[MemberOut])
async def list_members(
    ctx: ViewerCtx,
    principal: CurrentPrincipal,
    session: DbSessionDep,
    service: WorkspaceServiceDep,
) -> list[MemberOut]:
    rows = await service.list_members(session, principal.user_id, ctx.workspace.id)
    return [
        MemberOut(user_id=m.user_id, email=email, role=m.role, created_at=m.created_at)
        for m, email in rows
    ]


@router.post(
    "/{workspace_id}/members", status_code=status.HTTP_201_CREATED, response_model=MemberOut
)
async def add_member(
    body: MemberAdd,
    ctx: OwnerCtx,
    principal: CurrentPrincipal,
    session: DbSessionDep,
    service: WorkspaceServiceDep,
) -> MemberOut:
    member, email = await service.add_member(
        session, principal.user_id, ctx.workspace.id, body.email, body.role
    )
    return MemberOut(
        user_id=member.user_id, email=email, role=member.role, created_at=member.created_at
    )


@router.patch("/{workspace_id}/members/{user_id}", response_model=MemberOut)
async def change_member_role(
    user_id: uuid.UUID,
    body: MemberUpdate,
    ctx: OwnerCtx,
    principal: CurrentPrincipal,
    session: DbSessionDep,
    service: WorkspaceServiceDep,
) -> MemberOut:
    member, email = await service.change_role(
        session, principal.user_id, ctx.workspace.id, user_id, body.role
    )
    return MemberOut(
        user_id=member.user_id, email=email, role=member.role, created_at=member.created_at
    )


@router.delete("/{workspace_id}/members/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_member(
    user_id: uuid.UUID,
    ctx: ViewerCtx,
    principal: CurrentPrincipal,
    session: DbSessionDep,
    service: WorkspaceServiceDep,
) -> Response:
    await service.remove_member(session, principal.user_id, ctx.workspace.id, user_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
