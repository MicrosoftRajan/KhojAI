"""Workspace/membership queries. Every query is scoped by the caller's membership in
the application layer *and* runs under RLS (``tenant_transaction``)."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import or_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import User, Workspace, WorkspaceMember, WorkspaceRole


async def create_with_owner(session: AsyncSession, name: str, owner_id: uuid.UUID) -> Workspace:
    workspace = Workspace(id=uuid.uuid4(), name=name, created_by=owner_id)
    session.add(workspace)
    await session.flush()
    session.add(
        WorkspaceMember(
            workspace_id=workspace.id,
            user_id=owner_id,
            role=WorkspaceRole.OWNER.value,
            added_by=owner_id,
        )
    )
    await session.flush()
    await session.refresh(workspace)  # server defaults, now visible under RLS
    return workspace


async def get_membership(
    session: AsyncSession, workspace_id: uuid.UUID, user_id: uuid.UUID
) -> tuple[Workspace, WorkspaceRole] | None:
    row = (
        await session.execute(
            select(Workspace, WorkspaceMember.role)
            .join(WorkspaceMember, WorkspaceMember.workspace_id == Workspace.id)
            .where(
                Workspace.id == workspace_id,
                Workspace.deleted_at.is_(None),
                WorkspaceMember.user_id == user_id,
            )
        )
    ).first()
    return (row[0], WorkspaceRole(row[1])) if row else None


async def list_for_user(
    session: AsyncSession,
    user_id: uuid.UUID,
    limit: int,
    after: tuple[datetime, uuid.UUID] | None,
) -> Sequence[tuple[Workspace, str]]:
    stmt = (
        select(Workspace, WorkspaceMember.role)
        .join(WorkspaceMember, WorkspaceMember.workspace_id == Workspace.id)
        .where(WorkspaceMember.user_id == user_id, Workspace.deleted_at.is_(None))
        .order_by(Workspace.created_at, Workspace.id)
        .limit(limit)
    )
    if after is not None:
        stmt = stmt.where(tuple_(Workspace.created_at, Workspace.id) > tuple_(*after))
    return [(r[0], r[1]) for r in (await session.execute(stmt)).all()]


async def list_members(
    session: AsyncSession, workspace_id: uuid.UUID
) -> Sequence[tuple[WorkspaceMember, str]]:
    rows = await session.execute(
        select(WorkspaceMember, User.email_normalized)
        .join(User, User.id == WorkspaceMember.user_id)
        .where(WorkspaceMember.workspace_id == workspace_id)
        .order_by(WorkspaceMember.created_at, WorkspaceMember.user_id)
    )
    return [(r[0], r[1]) for r in rows.all()]


async def lock_owner_and_target_rows(
    session: AsyncSession, workspace_id: uuid.UUID, actor_id: uuid.UUID, target_id: uuid.UUID
) -> dict[uuid.UUID, WorkspaceMember]:
    """Lock every owner row plus the actor and target rows, in a stable order.

    Serialises concurrent role changes so the last-owner invariant cannot be raced."""
    rows = (
        await session.execute(
            select(WorkspaceMember)
            .where(
                WorkspaceMember.workspace_id == workspace_id,
                or_(
                    WorkspaceMember.role == WorkspaceRole.OWNER.value,
                    WorkspaceMember.user_id.in_([actor_id, target_id]),
                ),
            )
            .order_by(WorkspaceMember.user_id)
            .with_for_update()
        )
    ).scalars()
    return {m.user_id: m for m in rows}


def owner_count(rows: dict[uuid.UUID, WorkspaceMember]) -> int:
    return sum(1 for m in rows.values() if m.role == WorkspaceRole.OWNER.value)


async def add_member(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    role: WorkspaceRole,
    added_by: uuid.UUID,
) -> WorkspaceMember:
    member = WorkspaceMember(
        workspace_id=workspace_id, user_id=user_id, role=role.value, added_by=added_by
    )
    session.add(member)
    await session.flush()
    await session.refresh(member)
    return member
