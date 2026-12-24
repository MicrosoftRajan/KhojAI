"""Indexing queries, for two different callers.

API functions run inside ``tenant_transaction`` as the app role. Indexer functions run inside
``lease_transaction`` as the indexer role: the database rejects anything outside the leased
extraction, and these functions raise ``LeaseLostError`` instead of ignoring a refusal.
"""

from __future__ import annotations

import enum
import hashlib
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    ChunkKind,
    DocumentChunk,
    DocumentChunkSource,
    DocumentElement,
    DocumentPage,
    EmbeddingJob,
    EmbeddingSpace,
    IndexOperation,
    JobStatus,
    PageStatus,
    SpaceStatus,
)
from app.db.models.indexing import chunk_id
from app.db.repositories.processing import LeaseLostError
from app.services.embeddings.catalog import EmbeddingSpec

_INSUFFICIENT_PRIVILEGE = "42501"  # raised when a row violates an RLS policy


class IndexRequest(enum.StrEnum):
    QUEUED = "queued"
    ALREADY_ACTIVE = "already_active"
    NOT_FOUND = "not_found"  # missing, deleted, or the caller is not an editor
    NOT_EXTRACTED = "not_extracted"
    NO_ACTIVE_SPACE = "no_active_space"


@dataclass(frozen=True)
class ClaimedIndexJob:
    job_id: uuid.UUID
    document_id: uuid.UUID
    workspace_id: uuid.UUID
    source_job_id: uuid.UUID | None  # None for a purge
    operation: IndexOperation
    attempt: int
    chunk_profile: str


@dataclass(frozen=True)
class SourceRef:
    element_id: uuid.UUID
    row_start: int | None = None
    row_end: int | None = None


@dataclass(frozen=True)
class ChunkData:
    kind: ChunkKind
    content: str
    token_count: int
    sources: Sequence[SourceRef]
    section_path: Sequence[str] = ()


@dataclass(frozen=True)
class SourcePage:
    page_number: int
    status: PageStatus
    elements: Sequence[DocumentElement]


# ---------------------------------------------------------------- API (app role) ------


async def request_indexing(session: AsyncSession, document_id: uuid.UUID) -> IndexRequest:
    """Queue indexing of the newest finished extraction, once per embedding space in use."""
    result = await session.execute(select(func.app_request_indexing(document_id)))
    return IndexRequest(result.scalar_one())


async def latest_job(session: AsyncSession, document_id: uuid.UUID) -> EmbeddingJob | None:
    """The newest indexing job in the space that is searched."""
    return (
        await session.execute(
            select(EmbeddingJob)
            .join(EmbeddingSpace, EmbeddingSpace.id == EmbeddingJob.space_id)
            .where(
                EmbeddingJob.document_id == document_id,
                EmbeddingJob.operation == IndexOperation.INDEX,
                EmbeddingSpace.status == SpaceStatus.ACTIVE,
            )
            .order_by(EmbeddingJob.created_at.desc(), EmbeddingJob.id)
            .limit(1)
        )
    ).scalar_one_or_none()


# ---------------------------------------------------------------- indexer role ---------


async def claim(
    session: AsyncSession, *, token: str, lease_s: int, space_id: uuid.UUID, chunk_profile: str
) -> ClaimedIndexJob | None:
    """Claim one due job. ``token`` must be fresh, from ``secrets.token_urlsafe(32)``."""
    row = (
        await session.execute(
            text("SELECT * FROM indexer_claim_job(:token, :lease, :space, :profile)"),
            {"token": token, "lease": lease_s, "space": space_id, "profile": chunk_profile},
        )
    ).one_or_none()
    if row is None:
        return None
    return ClaimedIndexJob(
        job_id=row.job_id,
        document_id=row.document_id,
        workspace_id=row.workspace_id,
        source_job_id=row.source_job_id,
        operation=IndexOperation(row.operation),
        attempt=row.attempt,
        chunk_profile=chunk_profile,
    )


async def spaces(session: AsyncSession) -> Sequence[EmbeddingSpace]:
    return (
        (await session.execute(select(EmbeddingSpace).order_by(EmbeddingSpace.created_at)))
        .scalars()
        .all()
    )


def same_model(space: EmbeddingSpace, spec: EmbeddingSpec) -> bool:
    return (
        space.provider,
        space.model_id,
        space.model_revision,
        space.dimension,
        space.encoding_version,
    ) == (
        spec.provider,
        spec.model_id,
        spec.model_revision,
        spec.dimension,
        spec.encoding_version,
    )


async def heartbeat(session: AsyncSession, lease_s: int) -> None:
    if not (await session.execute(select(func.indexer_heartbeat(lease_s)))).scalar_one():
        raise LeaseLostError


async def complete(session: AsyncSession, *, vectors: int, skipped: int) -> None:
    """``vectors`` is the exact number Qdrant now holds for this document. The database refuses
    to complete the job unless it equals the number of chunks (zero for a purge)."""
    await _finish(session, "completed", None, vectors, skipped)


async def abandon(
    session: AsyncSession, outcome: Literal["retry", "failed"], error_code: str
) -> JobStatus:
    return await _finish(session, outcome, error_code, None, None)


async def _finish(
    session: AsyncSession, outcome: str, error: str | None, vectors: int | None, skipped: int | None
) -> JobStatus:
    status = (
        await session.execute(select(func.indexer_finish_job(outcome, error, vectors, skipped)))
    ).scalar()
    if status is None:
        raise LeaseLostError
    return JobStatus(status)


async def _require_lease(session: AsyncSession, job: ClaimedIndexJob) -> uuid.UUID:
    """RLS answers a lost lease with "no rows", which must not look like an empty document.
    Holds the lease until the transaction ends."""
    source = (
        await session.execute(text("SELECT source_job_id FROM indexer_leased_source()"))
    ).scalar()
    if source is None or source != job.source_job_id:
        raise LeaseLostError
    return job.source_job_id


async def load_pages(session: AsyncSession, job: ClaimedIndexJob) -> list[SourcePage]:
    """The extraction in reading order, including pages without content."""
    source = await _require_lease(session, job)
    elements: dict[uuid.UUID, list[DocumentElement]] = {}
    for element in (
        await session.execute(
            select(DocumentElement)
            .where(DocumentElement.job_id == source)
            .order_by(DocumentElement.page_id, DocumentElement.position)
        )
    ).scalars():
        elements.setdefault(element.page_id, []).append(element)
    pages = await session.execute(
        select(DocumentPage.id, DocumentPage.page_number, DocumentPage.status)
        .where(DocumentPage.job_id == source)
        .order_by(DocumentPage.page_number)
    )
    return [SourcePage(p.page_number, PageStatus(p.status), elements.get(p.id, [])) for p in pages]


async def saved_chunks(session: AsyncSession, job: ClaimedIndexJob) -> Sequence[DocumentChunk]:
    source = await _require_lease(session, job)
    rows = await session.execute(
        select(DocumentChunk)
        .where(
            DocumentChunk.source_job_id == source,
            DocumentChunk.chunk_profile == job.chunk_profile,
        )
        .order_by(DocumentChunk.sequence)
    )
    return rows.scalars().all()


async def save_chunks(
    session: AsyncSession, job: ClaimedIndexJob, chunks: Sequence[ChunkData]
) -> list[uuid.UUID]:
    """Save the complete, ordered chunk set and return the chunk ids. Repeating it changes
    nothing. Pages are taken from the source elements, not from the caller."""
    source = await _require_lease(session, job)
    wanted = {ref.element_id for chunk in chunks for ref in chunk.sources}
    located = {
        row.id: (row.page_number, row.page_id)
        for row in await session.execute(
            select(DocumentElement.id, DocumentElement.page_id, DocumentPage.page_number)
            .join(DocumentPage, DocumentPage.id == DocumentElement.page_id)
            .where(DocumentElement.job_id == source)
        )
        if row.id in wanted
    }
    if any(not chunk.sources for chunk in chunks) or len(located) != len(wanted):
        raise ValueError("every chunk needs sources from the leased extraction")

    ids = {
        "source_job_id": source,
        "document_id": job.document_id,
        "workspace_id": job.workspace_id,
    }
    chunk_rows, source_rows = [], []
    for sequence, chunk in enumerate(chunks):
        pages = [located[ref.element_id] for ref in chunk.sources]
        key = chunk_id(source, job.chunk_profile, sequence, chunk.content)
        first_number, first_id = min(pages)
        chunk_rows.append(
            {
                "id": key,
                "first_page_id": first_id,
                "chunk_profile": job.chunk_profile,
                "sequence": sequence,
                "page_start": first_number,
                "page_end": max(pages)[0],
                "kind": chunk.kind.value,
                "section_path": list(chunk.section_path),
                "content": chunk.content,
                "token_count": chunk.token_count,
                "content_sha256": hashlib.sha256(chunk.content.encode()).digest(),
                **ids,
            }
        )
        source_rows += [
            {
                "chunk_id": key,
                "ordinal": ordinal,
                "element_id": ref.element_id,
                "row_start": ref.row_start,
                "row_end": ref.row_end,
                **ids,
            }
            for ordinal, ref in enumerate(chunk.sources)
        ]
    if chunk_rows:
        try:
            # Only an identical chunk is skipped. The same position with other content means the
            # chunker changed without a new profile: that violates uq_document_chunks_sequence.
            await session.execute(
                insert(DocumentChunk).on_conflict_do_nothing(index_elements=["id"]), chunk_rows
            )
            await session.execute(
                insert(DocumentChunkSource).on_conflict_do_nothing(
                    index_elements=["chunk_id", "ordinal"]
                ),
                source_rows,
            )
        except DBAPIError as exc:
            if getattr(exc.orig, "sqlstate", None) == _INSUFFICIENT_PRIVILEGE:
                raise LeaseLostError from None
            raise
    return [row["id"] for row in chunk_rows]
