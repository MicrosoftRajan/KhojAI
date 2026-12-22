"""Workspace and membership use cases with RBAC invariants.

Invariants (enforced here, inside row-locked transactions, and backed by RLS):
- a workspace always keeps at least one owner;
- nobody changes their own role;
- only owners manage members or grant ``owner``;
- the actor's role is re-verified inside the locked transaction (no TOCTOU between the
  authorization dependency and the write).
"""

from __future__ import annotations

import base64
import binascii
import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.core.exceptions import (
    AppError,
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
)
from app.db.models import User, Workspace, WorkspaceMember, WorkspaceRole
from app.db.repositories import users as users_repo
from app.db.repositories import workspaces as ws_repo
from app.db.tenancy import tenant_transaction
from app.services.auth import throttle
from app.services.auth.credentials import InvalidEmailError, normalize_email


class LastOwnerError(ConflictError):
    code = "last_owner"
    message = "A workspace must keep at least one owner."


class AlreadyMemberError(ConflictError):
    code = "already_member"
    message = "The user is already a member of this workspace."


class UserNotFoundError(NotFoundError):
    code = "user_not_found"
    message = "No account exists for that email address."


class SelfRoleChangeError(PermissionDeniedError):
    code = "self_role_change"
    message = "You cannot change your own role."


class InvalidCursorError(AppError):
    status_code = 422
    code = "invalid_cursor"
    message = "The pagination cursor is invalid."


@dataclass(frozen=True, slots=True)
class WorkspaceContext:
    workspace: Workspace
    role: WorkspaceRole


def encode_cursor(created_at: datetime, ws_id: uuid.UUID) -> str:
    return base64.urlsafe_b64encode(f"{created_at.isoformat()}|{ws_id}".encode()).decode()


def decode_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    # Not signed: a tampered cursor can only reorder the caller's own (membership-filtered,
    # RLS-protected) results. Parsed strictly.
    try:
        if len(cursor) > 200:
            raise ValueError
        ts, ws = base64.urlsafe_b64decode(cursor.encode()).decode().split("|", 1)
        parsed = datetime.fromisoformat(ts)
        if parsed.tzinfo is None:
            raise ValueError
        return parsed, uuid.UUID(ws)
    except (ValueError, binascii.Error, UnicodeDecodeError) as exc:
        raise InvalidCursorError from exc


class WorkspaceService:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    async def resolve(
        self, session: AsyncSession, user_id: uuid.UUID, workspace_id: uuid.UUID
    ) -> WorkspaceContext:
        """Membership lookup. Non-members get 404 (no existence oracle)."""
        async with tenant_transaction(session, user_id):
            found = await ws_repo.get_membership(session, workspace_id, user_id)
        if found is None:
            raise NotFoundError
        return WorkspaceContext(workspace=found[0], role=found[1])

    async def create(self, session: AsyncSession, user_id: uuid.UUID, name: str) -> Workspace:
        async with tenant_transaction(session, user_id):
            return await ws_repo.create_with_owner(session, name, user_id)

    async def list_workspaces(
        self, session: AsyncSession, user_id: uuid.UUID, limit: int, cursor: str | None
    ) -> tuple[list[tuple[Workspace, WorkspaceRole]], str | None]:
        after = decode_cursor(cursor) if cursor else None
        async with tenant_transaction(session, user_id):
            rows = await ws_repo.list_for_user(session, user_id, limit + 1, after)
        items = [(ws, WorkspaceRole(role)) for ws, role in rows[:limit]]
        next_cursor = (
            encode_cursor(items[-1][0].created_at, items[-1][0].id)
            if len(rows) > limit and items
            else None
        )
        return items, next_cursor

    async def rename(
        self, session: AsyncSession, user_id: uuid.UUID, workspace_id: uuid.UUID, name: str
    ) -> WorkspaceContext:
        async with tenant_transaction(session, user_id):
            found = await ws_repo.get_membership(session, workspace_id, user_id)
            if found is None:
                raise NotFoundError
            workspace, role = found
            if role is not WorkspaceRole.OWNER:
                raise PermissionDeniedError
            workspace.name = name
            await session.flush()
            await session.refresh(workspace)
        return WorkspaceContext(workspace=workspace, role=role)

    async def list_members(
        self, session: AsyncSession, user_id: uuid.UUID, workspace_id: uuid.UUID
    ) -> list[tuple[WorkspaceMember, str]]:
        async with tenant_transaction(session, user_id):
            if await ws_repo.get_membership(session, workspace_id, user_id) is None:
                raise NotFoundError
            return list(await ws_repo.list_members(session, workspace_id))

    async def add_member(
        self,
        session: AsyncSession,
        actor_id: uuid.UUID,
        workspace_id: uuid.UUID,
        email: str,
        role: WorkspaceRole,
    ) -> tuple[WorkspaceMember, str]:
        # Atomic check-and-reserve: attempts (successful or not) count toward the limit,
        # which also bounds user_not_found probing.
        await throttle.reserve_member_add(session, self._settings, actor_id)

        try:
            email_normalized = normalize_email(email)
        except InvalidEmailError:
            raise UserNotFoundError from None

        try:
            async with tenant_transaction(session, actor_id):
                found = await ws_repo.get_membership(session, workspace_id, actor_id)
                if found is None:
                    raise NotFoundError
                if found[1] is not WorkspaceRole.OWNER:
                    raise PermissionDeniedError
                target = await users_repo.get_by_email(session, email_normalized)
                if target is None or not target.is_active:
                    raise UserNotFoundError
                member = await ws_repo.add_member(session, workspace_id, target.id, role, actor_id)
                return member, target.email_normalized
        except IntegrityError as exc:
            if "pk_workspace_members" in str(exc.orig):
                raise AlreadyMemberError from None
            raise

    async def change_role(
        self,
        session: AsyncSession,
        actor_id: uuid.UUID,
        workspace_id: uuid.UUID,
        target_id: uuid.UUID,
        new_role: WorkspaceRole,
    ) -> tuple[WorkspaceMember, str]:
        if target_id == actor_id:
            raise SelfRoleChangeError
        async with tenant_transaction(session, actor_id):
            rows = await ws_repo.lock_owner_and_target_rows(
                session, workspace_id, actor_id, target_id
            )
            actor = rows.get(actor_id)
            if actor is None or actor.role != WorkspaceRole.OWNER.value:
                # Only owner rows pass the FOR UPDATE (UPDATE-policy) filter: a missing
                # actor row means the actor is not, or is no longer, an owner.
                raise PermissionDeniedError
            target = rows.get(target_id)
            if target is None:
                raise NotFoundError
            if (
                target.role == WorkspaceRole.OWNER.value
                and new_role is not WorkspaceRole.OWNER
                and ws_repo.owner_count(rows) <= 1
            ):
                raise LastOwnerError
            target.role = new_role.value
            await session.flush()
            user = await session.get(User, target_id)
            return target, user.email_normalized if user else ""

    async def remove_member(
        self,
        session: AsyncSession,
        actor_id: uuid.UUID,
        workspace_id: uuid.UUID,
        target_id: uuid.UUID,
    ) -> None:
        async with tenant_transaction(session, actor_id):
            found = await ws_repo.get_membership(session, workspace_id, actor_id)
            if found is None:
                raise NotFoundError
            if found[1] is not WorkspaceRole.OWNER:
                # Non-owners may only leave. Their own row is not lockable under RLS
                # (FOR UPDATE requires the owner-only UPDATE policy) and they cannot be
                # the last owner, so a plain delete is safe.
                if target_id != actor_id:
                    raise PermissionDeniedError
                own = await session.get(WorkspaceMember, (workspace_id, actor_id))
                if own is None:
                    raise NotFoundError
                await session.delete(own)
                await session.flush()
                return

            rows = await ws_repo.lock_owner_and_target_rows(
                session, workspace_id, actor_id, target_id
            )
            actor = rows.get(actor_id)
            if actor is None or actor.role != WorkspaceRole.OWNER.value:
                raise PermissionDeniedError  # demoted concurrently
            target = rows.get(target_id)
            if target is None:
                raise NotFoundError
            if target.role == WorkspaceRole.OWNER.value and ws_repo.owner_count(rows) <= 1:
                raise LastOwnerError
            await session.delete(target)
            await session.flush()
