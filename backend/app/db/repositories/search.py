"""What the caller may search, and keyword search in it. App role, inside ``tenant_transaction``.

Every query names the workspace *and* runs under row-level security: either layer alone blocks
another workspace. Results are ids. The text is loaded separately.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import ARRAY, Boolean, Integer, Text, bindparam, select, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import EmbeddingSpace, SpaceStatus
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


async def active_space(session: AsyncSession) -> EmbeddingSpace | None:
    return (
        await session.execute(
            select(EmbeddingSpace).where(EmbeddingSpace.status == SpaceStatus.ACTIVE)
        )
    ).scalar_one_or_none()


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
