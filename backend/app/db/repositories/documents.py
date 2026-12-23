"""Document queries. Always scoped by the caller's membership in SQL *and* run under RLS
(``tenant_transaction``): either layer alone blocks cross-workspace access."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import func, insert, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Document, DocumentEvent, WorkspaceMember, WorkspaceRole


async def record_event(
    session: AsyncSession,
    kind: str,
    *,
    user_id: uuid.UUID | None,
    workspace_id: uuid.UUID | None = None,
    document_id: uuid.UUID | None = None,
    ip_hmac: bytes | None = None,
    reason: str | None = None,
) -> None:
    await session.execute(
        insert(DocumentEvent).values(
            id=uuid.uuid4(),
            kind=kind,
            user_id=user_id,
            workspace_id=workspace_id,
            document_id=document_id,
            ip_hmac=ip_hmac,
            reason=reason,
            created_at=func.clock_timestamp(),
        )
    )


async def count_user_events_since(
    session: AsyncSession, user_id: uuid.UUID, kind: str, since: datetime
) -> tuple[int, datetime | None]:
    row = (
        await session.execute(
            select(func.count(), func.min(DocumentEvent.created_at)).where(
                DocumentEvent.user_id == user_id,
                DocumentEvent.kind == kind,
                DocumentEvent.created_at > since,
            )
        )
    ).one()
    return int(row[0]), row[1]


async def find_live_by_hash(
    session: AsyncSession, workspace_id: uuid.UUID, sha256: bytes
) -> uuid.UUID | None:
    return (
        await session.execute(
            select(Document.id).where(
                Document.workspace_id == workspace_id,
                Document.sha256 == sha256,
                Document.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()


async def get_visible(
    session: AsyncSession, document_id: uuid.UUID, user_id: uuid.UUID, *, for_update: bool = False
) -> tuple[Document, WorkspaceRole] | None:
    """A live document plus the caller's role in its workspace, or None (missing,
    deleted, or not a member: indistinguishable on purpose)."""
    stmt = (
        select(Document, WorkspaceMember.role)
        .join(
            WorkspaceMember,
            (WorkspaceMember.workspace_id == Document.workspace_id)
            & (WorkspaceMember.user_id == user_id),
        )
        .where(Document.id == document_id, Document.deleted_at.is_(None))
    )
    if for_update:
        stmt = stmt.with_for_update(of=Document)
    row = (await session.execute(stmt)).first()
    return (row[0], WorkspaceRole(row[1])) if row else None


async def list_live(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    limit: int,
    before: tuple[datetime, uuid.UUID] | None,
) -> Sequence[Document]:
    """Newest first; keyset pagination on (created_at, id)."""
    stmt = (
        select(Document)
        .where(Document.workspace_id == workspace_id, Document.deleted_at.is_(None))
        .order_by(Document.created_at.desc(), Document.id.desc())
        .limit(limit)
    )
    if before is not None:
        stmt = stmt.where(tuple_(Document.created_at, Document.id) < tuple_(*before))
    return list((await session.execute(stmt)).scalars().all())
