"""Indexes one leased extraction: chunk, save, embed, upsert, remove what is outdated, verify.

PostgreSQL refuses every write outside a live lease. Qdrant cannot, so the lease is renewed
right before each Qdrant write, and Qdrant's timeout is far shorter than a lease. A write that
still arrives late is harmless: either identical, or without a chunk row and thus never shown.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
import uuid
from collections.abc import Callable, Sequence

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import DocumentChunk, EmbeddingSpace, IndexOperation, SpaceStatus
from app.db.repositories import indexing as repo
from app.db.repositories.indexing import ClaimedIndexJob
from app.db.repositories.processing import LeaseLostError
from app.db.tenancy import lease_transaction
from app.services.chunking.base import CHUNK_PROFILE, ChunkingError, elements_of
from app.services.chunking.structure import chunk_document
from app.services.chunking.tokens import TokenCounter
from app.services.embeddings.base import MAX_BATCH, EmbeddingError, EmbeddingProvider
from app.services.leases import while_leased
from app.services.vectorstore.chunk_index import ChunkIndex, ChunkPoint, VectorStoreError

logger = logging.getLogger("patramiq.indexing")

OpenIndex = Callable[[EmbeddingSpace], ChunkIndex]


class _Problem(Exception):
    def __init__(self, code: str, retryable: bool) -> None:
        super().__init__(code)
        self.code, self.retryable = code, retryable


class IndexingPipeline:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        counter: TokenCounter,
        embedder: EmbeddingProvider,
        open_index: OpenIndex,
        lease_s: int = 120,
    ) -> None:
        self._sessions = sessions
        self._counter = counter
        self._embedder = embedder
        self._open_index = open_index
        self._lease_s = lease_s

    async def spaces(self) -> list[EmbeddingSpace]:
        """Spaces this process may work on: those of its own model, and retired ones, which can
        only have purges left. Another model's vectors must never be mixed in."""
        async with self._sessions() as session, session.begin():
            found = await repo.spaces(session)
        return [
            s
            for s in found
            if s.status == SpaceStatus.RETIRED or repo.same_model(s, self._embedder.spec)
        ]

    async def run_once(self, stop: asyncio.Event | None = None) -> bool:
        """Claim and process one job in any space. False: nothing was due."""
        for space in await self.spaces():
            if stop is not None and stop.is_set():
                return False
            if await self._run_space(space):
                return True
        return False

    async def _run_space(self, space: EmbeddingSpace) -> bool:
        token = secrets.token_urlsafe(32)
        claimed_at = time.monotonic()
        async with self._sessions() as session, session.begin():
            job = await repo.claim(
                session,
                token=token,
                lease_s=self._lease_s,
                space_id=space.id,
                chunk_profile=CHUNK_PROFILE,
            )
        if job is None:
            return False
        facts = {"job_id": str(job.job_id), "operation": job.operation, "attempt": job.attempt}
        logger.info("index_job_claimed", extra=facts)
        try:
            code = await while_leased(
                self._sessions,
                repo.heartbeat,
                token,
                self._lease_s,
                claimed_at,
                lambda: self._attempt(space, job, token),
            )
        except LeaseLostError:
            logger.warning("index_job_lease_lost", extra=facts)
        else:
            logger.info("index_job_finished", extra={**facts, "reason": code or "completed"})
        return True

    async def _attempt(self, space: EmbeddingSpace, job: ClaimedIndexJob, token: str) -> str | None:
        """None, or the error code with which the attempt ended."""
        index = self._open_index(space)
        try:
            if job.operation is IndexOperation.PURGE:
                await self._reduce_to(index, job, token, set())
                skipped = wanted = 0
            else:
                wanted, skipped = await self._index(space, index, job, token)
            async with self._sessions() as session, lease_transaction(session, token):
                await repo.complete(session, vectors=wanted, skipped=skipped)
            return None
        except LeaseLostError:
            raise
        except _Problem as exc:
            problem = exc
        except ChunkingError as exc:
            problem = _Problem(exc.code, False)
        except EmbeddingError as exc:
            problem = _Problem(exc.code, exc.retryable)
        except VectorStoreError as exc:
            problem = _Problem(exc.code, True)
        except Exception:
            logger.error("index_job_error", extra={"job_id": str(job.job_id)}, exc_info=True)
            problem = _Problem("internal_error", True)
        async with self._sessions() as session, lease_transaction(session, token):
            outcome = "retry" if problem.retryable else "failed"
            await repo.abandon(session, outcome, problem.code)  # type: ignore[arg-type]
        return problem.code

    async def _fence(self, token: str) -> None:
        async with self._sessions() as session, lease_transaction(session, token):
            await repo.heartbeat(session, self._lease_s)

    async def _index(
        self, space: EmbeddingSpace, index: ChunkIndex, job: ClaimedIndexJob, token: str
    ) -> tuple[int, int]:
        async with self._sessions() as session, lease_transaction(session, token):
            pages = await repo.load_pages(session, job)
            session.expunge_all()
        result = await asyncio.to_thread(
            chunk_document, elements_of(pages), len(pages), self._counter
        )
        async with self._sessions() as session, lease_transaction(session, token):
            await repo.save_chunks(session, job, result.chunks)
            # Read back: vectors are made from exactly what the database holds.
            chunks = await repo.saved_chunks(session, job)
            session.expunge_all()

        present = await index.points(job.workspace_id, job.document_id)
        missing = [c for c in chunks if c.id not in present]
        missing.sort(key=lambda c: (c.token_count, c.sequence))  # little padding per batch
        for i in range(0, len(missing), MAX_BATCH):
            await self._store(space, index, token, missing[i : i + MAX_BATCH])
        await self._reduce_to(index, job, token, {c.id for c in chunks})
        return len(chunks), result.skipped

    async def _store(
        self,
        space: EmbeddingSpace,
        index: ChunkIndex,
        token: str,
        chunks: Sequence[DocumentChunk],
    ) -> None:
        embeddings = await self._embedder.embed_documents([c.content for c in chunks])
        points = [
            ChunkPoint(
                chunk_id=c.id,
                workspace_id=c.workspace_id,
                document_id=c.document_id,
                source_job_id=c.source_job_id,
                space_id=space.id,
                chunk_profile=c.chunk_profile,
                sequence=c.sequence,
                page_start=c.page_start,
                page_end=c.page_end,
                kind=c.kind,
                vector=e.vector,
            )
            for c, e in zip(chunks, embeddings, strict=True)
        ]
        await self._fence(token)
        await index.upsert(points)

    async def _reduce_to(
        self, index: ChunkIndex, job: ClaimedIndexJob, token: str, wanted: set[uuid.UUID]
    ) -> None:
        """Remove every other vector of the document, then prove that exactly these remain."""
        stored = set(await index.points(job.workspace_id, job.document_id))
        if stale := sorted(stored - wanted):
            await self._fence(token)
            await index.delete(stale)
            stored = set(await index.points(job.workspace_id, job.document_id))
        if stored != wanted:
            raise _Problem("vector_mismatch", True)
