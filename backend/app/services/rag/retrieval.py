"""Finds the passages of a workspace that may answer a question.

Semantic search (Qdrant) and keyword search (PostgreSQL) run side by side and are merged by rank.
Both return ids only, and those are hints: the text comes from PostgreSQL under row-level security,
and only from chunks that are part of a document's current index. A wrong, outdated or planted
vector can therefore waste a candidate slot, but never add text.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import NotFoundError, ServiceUnavailableError
from app.db.models import EmbeddingSpace
from app.db.repositories import search as repo
from app.db.repositories.indexing import same_model
from app.db.repositories.search import KeywordHit, Passage, SearchableDocument
from app.db.tenancy import tenant_transaction
from app.services.embeddings.base import EmbeddingError, EmbeddingProvider
from app.services.rag.query import Question, QuestionError
from app.services.vectorstore.chunk_index import ChunkIndex, Hit, VectorStoreError

logger = logging.getLogger("patramiq.rag")

CANDIDATES = 30  # from each search
KEEP = 20
RRF_K = 60
_STATEMENT_TIMEOUT = "57014"


class SearchUnavailableError(ServiceUnavailableError):
    """Also when only one of the two searches is down: a silently worse answer would look like
    "not in your documents"."""

    code = "search_unavailable"
    message = "Search is temporarily unavailable."


@dataclass(frozen=True)
class Candidate:
    passage: Passage
    score: float  # from ranks: orders candidates, says nothing about relevance
    semantic_rank: int | None
    keyword_rank: int | None
    similarity: float | None = None  # cosine; comparable only within one embedding model
    exact: bool = False  # contains an amount, date or section number of the question


@dataclass(frozen=True)
class Retrieval:
    candidates: list[Candidate] = field(default_factory=list)  # best first
    searched: list[uuid.UUID] = field(default_factory=list)
    not_searched: list[uuid.UUID] = field(default_factory=list)  # live, but without current index
    dropped: int = 0  # hits without a usable chunk


def fuse(*rankings: Sequence[uuid.UUID]) -> list[tuple[uuid.UUID, float]]:
    """Reciprocal rank fusion, best first. Equal scores are ordered by id, so results repeat."""
    scores: dict[uuid.UUID, float] = {}
    for ranking in rankings:
        for rank, item in enumerate(ranking, 1):
            scores[item] = scores.get(item, 0.0) + 1 / (RRF_K + rank)
    return sorted(scores.items(), key=lambda pair: (-pair[1], pair[0]))


def merge(
    semantic: Sequence[Hit], keyword: Sequence[KeywordHit], passages: Sequence[Passage]
) -> tuple[list[Candidate], int]:
    """The candidates, and how many hits had no usable passage. Those are removed before ranking,
    so they do not even push others down."""
    loaded = {p.chunk_id: p for p in passages}

    def usable(hits: Sequence[Hit] | Sequence[KeywordHit]) -> list[uuid.UUID]:
        return [
            h.chunk_id
            for h in hits
            if h.chunk_id in loaded and loaded[h.chunk_id].document_id == h.document_id
        ]

    rankings = usable(semantic), usable(keyword)
    ranks = [{item: rank for rank, item in enumerate(r, 1)} for r in rankings]
    similarity = {h.chunk_id: h.score for h in semantic}
    exact = {h.chunk_id for h in keyword if h.exact}
    candidates: list[Candidate] = []
    seen: set[bytes] = set()
    for chunk_id, score in fuse(*rankings):
        passage = loaded[chunk_id]
        if passage.content_sha256 in seen:  # the same text, also when from another document
            continue
        seen.add(passage.content_sha256)
        candidates.append(
            Candidate(
                passage,
                score,
                ranks[0].get(chunk_id),
                ranks[1].get(chunk_id),
                similarity[chunk_id] if chunk_id in ranks[0] else None,
                chunk_id in exact,
            )
        )
    dropped = len(semantic) + len(keyword) - sum(map(len, rankings))
    return candidates[:KEEP], dropped


class Retriever:
    def __init__(
        self, embedder: EmbeddingProvider, open_index: Callable[[EmbeddingSpace], ChunkIndex]
    ) -> None:
        self._embedder = embedder
        self._open_index = open_index

    async def retrieve(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID,
        question: Question,
        document_ids: Sequence[uuid.UUID] | None = None,
    ) -> Retrieval:
        """The caller has checked the membership. Without one, nothing is found here either.

        Raises NotFoundError if any of ``document_ids`` is not a live document of the workspace,
        QuestionError if the model cannot take the question, SearchUnavailableError otherwise.
        No transaction is open while waiting for the embedder or Qdrant, except the one of the
        keyword search running at the same time.
        """
        started = time.monotonic()
        async with tenant_transaction(session, user_id):
            live = await repo.live_documents(session, workspace_id, document_ids)
            if document_ids is not None and not live.issuperset(document_ids):
                raise NotFoundError
            space = await repo.active_space(session)
            documents = (
                await repo.searchable_documents(session, workspace_id, space.id, document_ids)
                if space
                else []
            )
        searched = [d.document_id for d in documents]
        not_searched = sorted(live.difference(searched))
        if space is None or not documents:
            return Retrieval(not_searched=not_searched)
        if not same_model(space, self._embedder.spec):
            logger.error("search_unavailable", extra={"reason": "embedding_space_mismatch"})
            raise SearchUnavailableError

        try:
            async with asyncio.TaskGroup() as group:
                semantic = group.create_task(
                    self._semantic(space, workspace_id, searched, question.text)
                )
                keyword = group.create_task(
                    self._keyword(session, user_id, workspace_id, documents, question)
                )
        except ExceptionGroup as failed:  # the other search has been cancelled
            raise failed.exceptions[0] from None
        hits: list[Hit | KeywordHit] = [*semantic.result(), *keyword.result()]
        found_in = {h.document_id for h in hits}

        async with tenant_transaction(session, user_id):
            # Finds nothing for a document deleted or extracted anew in the meantime: row-level
            # security hides the first, and the second has lost its old chunks.
            passages = await repo.load_passages(
                session,
                workspace_id,
                [d for d in documents if d.document_id in found_in],
                list({h.chunk_id for h in hits}),
            )
        candidates, dropped = merge(semantic.result(), keyword.result(), passages)
        logger.info(
            "retrieved",
            extra={
                "workspace_id": str(workspace_id),
                "documents": len(searched),
                "semantic": len(semantic.result()),
                "keyword": len(keyword.result()),
                "dropped": dropped,
                "candidates": len(candidates),
                "ms": round((time.monotonic() - started) * 1000),
            },
        )
        return Retrieval(candidates, searched, not_searched, dropped)

    async def _semantic(
        self,
        space: EmbeddingSpace,
        workspace_id: uuid.UUID,
        document_ids: Sequence[uuid.UUID],
        text: str,
    ) -> list[Hit]:
        try:
            # Every time, because the embedder may have been restarted with another model.
            await self._embedder.verify()
            vector = (await self._embedder.embed_query(text)).vector
            return await self._open_index(space).search(
                workspace_id, document_ids, vector, CANDIDATES
            )
        except (EmbeddingError, VectorStoreError) as exc:
            if exc.code == "embedding_too_long":
                raise QuestionError("question_too_long") from None
            logger.warning("search_unavailable", extra={"reason": exc.code})
            raise SearchUnavailableError from None

    async def _keyword(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID,
        documents: Sequence[SearchableDocument],
        question: Question,
    ) -> list[KeywordHit]:
        try:
            async with tenant_transaction(session, user_id):
                return await repo.keyword_search(
                    session, workspace_id, documents, question.terms, CANDIDATES
                )
        except DBAPIError as exc:
            if getattr(exc.orig, "sqlstate", None) != _STATEMENT_TIMEOUT:
                raise
            logger.warning("search_unavailable", extra={"reason": "keyword_search_timeout"})
            raise SearchUnavailableError from None
