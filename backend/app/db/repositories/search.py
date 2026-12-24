"""What the caller may search, keyword search in it, and the text of what was found. App role,
inside ``tenant_transaction``.

Every query names the workspace *and* runs under row-level security: either layer alone blocks
another workspace. Searches return ids. ``load_passages`` is the only way from an id to text.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import ARRAY, Boolean, Integer, Text, bindparam, select, text, tuple_
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    Document,
    DocumentChunk,
    DocumentChunkSource,
    DocumentElement,
    DocumentPage,
    EmbeddingSpace,
    SpaceStatus,
)
from app.services.rag.query import Term


@dataclass(frozen=True)
class SearchableDocument:
    """A live document with its current index: only chunks of exactly this extraction and chunk
    profile may be used."""

    document_id: uuid.UUID
    source_job_id: uuid.UUID
    chunk_profile: str


@dataclass(frozen=True)
class KeywordHit:
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    exact: int  # how many exact terms the chunk contains
    words: int  # how many other terms


@dataclass(frozen=True)
class Passage:
    """A chunk the caller may read. ``content`` and ``section_path`` are untrusted document text."""

    chunk_id: uuid.UUID
    workspace_id: uuid.UUID
    document_id: uuid.UUID
    source_job_id: uuid.UUID
    sequence: int
    page_start: int
    page_end: int
    kind: str
    section_path: list[str]
    content: str
    token_count: int
    content_sha256: bytes


async def active_space(session: AsyncSession) -> EmbeddingSpace | None:
    return (
        await session.execute(
            select(EmbeddingSpace).where(EmbeddingSpace.status == SpaceStatus.ACTIVE)
        )
    ).scalar_one_or_none()


async def live_documents(
    session: AsyncSession, workspace_id: uuid.UUID, document_ids: Sequence[uuid.UUID] | None = None
) -> set[uuid.UUID]:
    """The documents of a workspace, or those of ``document_ids`` among them, indexed or not."""
    query = select(Document.id).where(
        Document.workspace_id == workspace_id, Document.deleted_at.is_(None)
    )
    if document_ids is not None:
        query = query.where(Document.id.in_(document_ids))
    return set((await session.execute(query)).scalars())


# The last completed index of each document, unless a newer extraction has replaced its content.
_SEARCHABLE = text(
    """
    SELECT DISTINCT ON (j.document_id) j.document_id, j.source_job_id, j.chunk_profile
      FROM embedding_jobs j
      JOIN documents d ON d.id = j.document_id AND d.workspace_id = j.workspace_id
      JOIN processing_jobs p ON p.id = j.source_job_id
     WHERE j.workspace_id = :workspace AND d.deleted_at IS NULL
       AND j.space_id = :space AND j.operation = 'index' AND j.status = 'completed'
       AND (CAST(:documents AS uuid[]) IS NULL OR j.document_id = ANY(:documents))
       AND NOT EXISTS (
           SELECT 1 FROM processing_jobs newer
            WHERE newer.document_id = j.document_id AND newer.status = 'completed'
              AND newer.finished_at > p.finished_at)
     ORDER BY j.document_id, j.finished_at DESC, j.id
    """
).bindparams(
    bindparam("workspace", type_=UUID(as_uuid=True)),
    bindparam("space", type_=UUID(as_uuid=True)),
    bindparam("documents", type_=ARRAY(UUID(as_uuid=True))),
)


async def searchable_documents(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    space_id: uuid.UUID,
    document_ids: Sequence[uuid.UUID] | None = None,
) -> list[SearchableDocument]:
    """The indexed documents of a workspace, or those of ``document_ids`` among them."""
    rows = await session.execute(
        _SEARCHABLE,
        {
            "workspace": workspace_id,
            "space": space_id,
            "documents": None if document_ids is None else list(document_ids),
        },
    )
    return [SearchableDocument(r.document_id, r.source_job_id, r.chunk_profile) for r in rows]


# ``phraseto_tsquery`` reads its argument as plain words, never as query syntax. A term counts once
# however many of its spellings match. Order: exact terms, number of words, frequency, then id, so
# equal chunks always come in the same order.
# Large search vectors are stored compressed. ``|| ''`` unpacks each one once for all comparisons,
# and ts_rank costs far less than ts_rank_cd. Together this was 3 to 10 times faster for broad
# questions on 100,000 chunks (test_timing_at_100_000_chunks).
_KEYWORD = text(
    """
    WITH spelling AS MATERIALIZED (
        SELECT s.term, s.exact, phraseto_tsquery('simple', s.phrase) AS query
          FROM unnest(CAST(:terms AS integer[]), CAST(:exact AS boolean[]),
                      CAST(:phrases AS text[])) AS s (term, exact, phrase)
    ), wanted AS MATERIALIZED (
        SELECT CAST(string_agg('(' || CAST(query AS text) || ')', ' | ') AS tsquery) AS query
          FROM spelling WHERE numnode(query) > 0
    ), found AS MATERIALIZED (
        SELECT c.id, c.document_id, c.search_vector || CAST('' AS tsvector) AS words
          FROM unnest(CAST(:documents AS uuid[]), CAST(:sources AS uuid[]),
                      CAST(:profiles AS text[])) AS s (document_id, source_job_id, chunk_profile)
          JOIN document_chunks c ON c.document_id = s.document_id
           AND c.source_job_id = s.source_job_id AND c.chunk_profile = s.chunk_profile
         WHERE c.workspace_id = :workspace
           AND c.search_vector @@ (SELECT query FROM wanted)
    )
    SELECT f.id, f.document_id, m.exact, m.words
      FROM found f
      CROSS JOIN LATERAL (
          SELECT count(DISTINCT t.term) FILTER (WHERE t.exact) AS exact,
                 count(DISTINCT t.term) FILTER (WHERE NOT t.exact) AS words
            FROM spelling t WHERE numnode(t.query) > 0 AND f.words @@ t.query) m
     ORDER BY m.exact DESC, m.words DESC,
              ts_rank(f.words, (SELECT query FROM wanted)) DESC, f.id
     LIMIT :limit
    """
).bindparams(
    bindparam("terms", type_=ARRAY(Integer)),
    bindparam("exact", type_=ARRAY(Boolean)),
    bindparam("phrases", type_=ARRAY(Text)),
    bindparam("documents", type_=ARRAY(UUID(as_uuid=True))),
    bindparam("sources", type_=ARRAY(UUID(as_uuid=True))),
    bindparam("profiles", type_=ARRAY(Text)),
    bindparam("workspace", type_=UUID(as_uuid=True)),
    bindparam("limit", type_=Integer),
)


async def keyword_search(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    documents: Sequence[SearchableDocument],
    terms: Sequence[Term],
    limit: int,
) -> list[KeywordHit]:
    """Chunks with at least one of the terms, best first."""
    spellings = [(i, t.exact, p) for i, t in enumerate(terms) for p in t.phrases]
    if not documents or not spellings:
        return []
    rows = await session.execute(
        _KEYWORD,
        {
            "terms": [s[0] for s in spellings],
            "exact": [s[1] for s in spellings],
            "phrases": [s[2] for s in spellings],
            "documents": [d.document_id for d in documents],
            "sources": [d.source_job_id for d in documents],
            "profiles": [d.chunk_profile for d in documents],
            "workspace": workspace_id,
            "limit": limit,
        },
    )
    return [KeywordHit(r.id, r.document_id, r.exact, r.words) for r in rows]


_PASSAGE = (
    DocumentChunk.id,
    DocumentChunk.workspace_id,
    DocumentChunk.document_id,
    DocumentChunk.source_job_id,
    DocumentChunk.sequence,
    DocumentChunk.page_start,
    DocumentChunk.page_end,
    DocumentChunk.kind,
    DocumentChunk.section_path,
    DocumentChunk.content,
    DocumentChunk.token_count,
    DocumentChunk.content_sha256,
)


async def load_passages(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    documents: Sequence[SearchableDocument],
    chunk_ids: Sequence[uuid.UUID],
) -> list[Passage]:
    """Those of ``chunk_ids`` that belong to the current index of ``documents``, in no order."""
    if not documents or not chunk_ids:
        return []
    current = tuple_(
        DocumentChunk.document_id, DocumentChunk.source_job_id, DocumentChunk.chunk_profile
    )
    rows: Iterable[Any] = await session.execute(
        select(*_PASSAGE).where(
            DocumentChunk.workspace_id == workspace_id,
            DocumentChunk.id.in_(chunk_ids),
            current.in_([(d.document_id, d.source_job_id, d.chunk_profile) for d in documents]),
        )
    )
    return [Passage(*row) for row in rows]


@dataclass(frozen=True)
class SourceElement:
    """An extracted element a chunk was made from. ``text`` and ``data`` are untrusted."""

    element_id: uuid.UUID
    page_number: int
    warnings: tuple[str, ...]
    text: str
    data: dict[str, Any] | None
    row_start: int | None
    row_end: int | None


@dataclass(frozen=True)
class ChunkOrigin:
    document_name: str
    sources: list[SourceElement]  # in reading order


async def load_origins(
    session: AsyncSession, workspace_id: uuid.UUID, chunk_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, ChunkOrigin]:
    """Where chunks come from. A chunk that the caller may no longer read, or whose document was
    deleted or extracted anew, is missing from the result."""
    rows = await session.execute(
        select(
            DocumentChunkSource.chunk_id,
            Document.display_name,
            DocumentElement.id,
            DocumentPage.page_number,
            DocumentPage.warnings,
            DocumentElement.text,
            DocumentElement.data,
            DocumentChunkSource.row_start,
            DocumentChunkSource.row_end,
        )
        .join(Document, Document.id == DocumentChunkSource.document_id)
        .join(DocumentElement, DocumentElement.id == DocumentChunkSource.element_id)
        .join(DocumentPage, DocumentPage.id == DocumentElement.page_id)
        .where(
            DocumentChunkSource.workspace_id == workspace_id,
            DocumentChunkSource.chunk_id.in_(chunk_ids),
            Document.deleted_at.is_(None),
        )
        .order_by(DocumentChunkSource.chunk_id, DocumentChunkSource.ordinal)
    )
    found: dict[uuid.UUID, ChunkOrigin] = {}
    for chunk_id, name, element_id, page, warnings, content, data, first, last in rows:
        origin = found.setdefault(chunk_id, ChunkOrigin(name, []))
        origin.sources.append(
            SourceElement(element_id, page, tuple(warnings), content, data, first, last)
        )
    return found
