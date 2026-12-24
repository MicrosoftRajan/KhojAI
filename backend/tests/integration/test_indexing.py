"""Chunk and indexing schema (migration 0006), against real Postgres as the real roles: state
machine, lease fencing, tenant isolation and least privilege. No indexer process exists yet;
these tests act as one through the repository, and as an attacker through raw SQL."""

from __future__ import annotations

import asyncio
import secrets
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.db.models import ChunkKind, DocumentChunk, EmbeddingJob, IndexOperation, JobStatus
from app.db.repositories import indexing as repo
from app.db.repositories import processing as processing_repo
from app.db.repositories.indexing import ChunkData, IndexRequest, SourceRef
from app.db.repositories.processing import LeaseLostError
from app.db.session import create_session_factory
from app.db.tenancy import lease_transaction, tenant_transaction
from app.services.documents.reconcile import reconcile
from app.services.storage.local import LocalStorageBackend
from tests.integration import test_processing as tp

pytestmark = pytest.mark.integration

# Fixtures shared with the processing tests.
env = tp.env
app_engine = tp.app_engine
worker_engine = tp.worker_engine
broker_engine = tp.broker_engine

PROFILE = "structure-v1"


@pytest.fixture
async def indexer_engine(migrator_engine: AsyncEngine) -> AsyncIterator[AsyncEngine]:
    engine = tp._role_engine("patramiq_indexer")
    yield engine
    await engine.dispose()


@dataclass
class Ix:
    env: tp.Env
    engine: AsyncEngine
    space: uuid.UUID

    async def add_space(self, status: str) -> uuid.UUID:
        space = uuid.uuid4()
        await self.env.sql(
            "INSERT INTO embedding_spaces (id, slug, provider, model_id, model_revision, "
            "dimension, encoding_version, collection, status) "
            "VALUES (:id, :slug, 'fake', 'm', 'r', 2, 'v1', :slug, :status)",
            id=space,
            slug=f"s-{space.hex}",
            status=status,
        )
        return space

    async def extract(self, tenant: tp.Tenant, *contents: str) -> uuid.UUID:
        """Runs a whole extraction of ``tenant.doc``, as the extraction worker."""
        await self.env.enqueue(tenant)
        job, token = await self.env.must_claim()
        assert job.document_id == tenant.doc
        for number in range(1, tp.PAGES + 1):
            await self.env.save(token, job, tp.page(number, contents[0] if contents else "अ"))
        await self.env.leased(token, lambda s: processing_repo.finish(s, "completed"))
        return job.job_id

    async def claim(
        self, space: uuid.UUID | None = None, profile: str = PROFILE
    ) -> tuple[repo.ClaimedIndexJob | None, str]:
        token = secrets.token_urlsafe(32)
        async with create_session_factory(self.engine)() as session, session.begin():
            job = await repo.claim(
                session,
                token=token,
                lease_s=60,
                space_id=space or self.space,
                chunk_profile=profile,
            )
        return job, token

    async def must_claim(self, *args: Any, **kw: Any) -> tuple[repo.ClaimedIndexJob, str]:
        job, token = await self.claim(*args, **kw)
        assert job is not None
        return job, token

    async def leased(self, token: str, call: Callable[[AsyncSession], Awaitable[Any]]) -> Any:
        async with (
            create_session_factory(self.engine)() as session,
            lease_transaction(session, token),
        ):
            return await call(session)

    async def chunks(self, token: str, job: repo.ClaimedIndexJob) -> list[ChunkData]:
        """One text chunk across all pages, then one table chunk per page."""
        pages = await self.leased(token, lambda s: repo.load_pages(s, job))
        headings = [SourceRef(p.elements[0].id) for p in pages]
        text_chunk = ChunkData(ChunkKind.TEXT, "नमस्ते, hello", 5, headings, ["Leave", "अवकाश"])
        return [
            text_chunk,
            *(
                ChunkData(ChunkKind.TABLE, f"table {p.page_number}", 3, [SourceRef(e.id, 0, 0)])
                for p in pages
                for e in p.elements[1:]
            ),
        ]

    async def index(self, space: uuid.UUID | None = None, profile: str = PROFILE) -> int:
        """Claims and finishes one index job as a well-behaved indexer."""
        job, token = await self.must_claim(space, profile=profile)
        chunks = await self.chunks(token, job)
        saved = await self.leased(token, lambda s: repo.save_chunks(s, job, chunks))
        await self.leased(token, lambda s: repo.complete(s, vectors=len(saved), skipped=0))
        return len(saved)

    async def expire(self, job: uuid.UUID) -> None:
        await self.env.sql(
            "UPDATE embedding_jobs SET lease_expires_at = now() - interval '1 s' WHERE id = :j",
            j=job,
        )

    async def due(self) -> None:
        await self.env.sql("UPDATE embedding_jobs SET run_after = now() WHERE status = 'queued'")

    async def delete(self, tenant: tp.Tenant) -> None:
        await self.env.sql(
            "UPDATE documents SET status = 'deleting', deleted_at = now() WHERE id = :d",
            d=tenant.doc,
        )

    async def as_app(self, tenant: tp.Tenant, call: Callable[[AsyncSession], Any]) -> Any:
        async with (
            create_session_factory(self.env.app)() as session,
            tenant_transaction(session, tenant.user),
        ):
            return await call(session)

    async def request(self, tenant: tp.Tenant, doc: uuid.UUID | None = None) -> IndexRequest:
        result = await self.as_app(tenant, lambda s: repo.request_indexing(s, doc or tenant.doc))
        return IndexRequest(result)

    async def jobs(self, operation: str = "index") -> list[tuple[str, str | None]]:
        async with self.env.admin.connect() as conn:
            rows = await conn.execute(
                text(
                    "SELECT status, error_code FROM embedding_jobs WHERE operation = :o "
                    "ORDER BY created_at, status"
                ),
                {"o": operation},
            )
            return [(r.status, r.error_code) for r in rows]

    async def count(self, table: str) -> int:
        return int(await self.env.sql(f"SELECT count(*) FROM {table}"))  # noqa: S608


@pytest.fixture
async def ix(env: tp.Env, indexer_engine: AsyncEngine) -> Ix:
    result = Ix(env, indexer_engine, uuid.uuid4())
    result.space = await result.add_space("active")
    return result


# ---------------------------------------------------------------- lifecycle -----------


async def test_lifecycle_keeps_order_sources_and_pages(ix: Ix) -> None:
    source = await ix.extract(ix.env.a)
    assert await ix.jobs() == [("queued", None)]
    job, token = await ix.must_claim()
    assert (job.document_id, job.workspace_id) == (ix.env.a.doc, ix.env.a.ws)
    assert (job.source_job_id, job.operation, job.attempt) == (source, IndexOperation.INDEX, 1)
    chunks = await ix.chunks(token, job)
    ids = await ix.leased(token, lambda s: repo.save_chunks(s, job, chunks))
    await ix.leased(token, lambda s: repo.heartbeat(s, 60))
    await ix.leased(token, lambda s: repo.complete(s, vectors=3, skipped=1))

    async def read(s: AsyncSession) -> tuple[Any, Any, Any]:
        stored = (await s.execute(select(DocumentChunk).order_by(DocumentChunk.sequence))).scalars()
        cited = await s.execute(
            text(
                "SELECT c.sequence, p.page_number, x.row_start FROM document_chunk_sources x "
                "JOIN document_chunks c ON c.id = x.chunk_id "
                "JOIN document_elements e ON e.id = x.element_id "
                "JOIN document_pages p ON p.id = e.page_id ORDER BY c.sequence, x.ordinal"
            )
        )
        return list(stored), [tuple(r) for r in cited], await repo.latest_job(s, ix.env.a.doc)

    stored, cited, latest = await ix.as_app(ix.env.a, read)
    assert [c.id for c in stored] == ids
    assert [(c.page_start, c.page_end, c.kind) for c in stored] == [
        (1, 2, "text"),
        (1, 1, "table"),
        (2, 2, "table"),
    ]
    assert (stored[0].content, stored[0].section_path) == ("नमस्ते, hello", ["Leave", "अवकाश"])
    assert cited == [(0, 1, None), (0, 2, None), (1, 1, 0), (2, 2, 0)]
    assert (latest.status, latest.chunk_count, latest.skipped_count) == ("completed", 3, 1)
    assert latest.requested_by == ix.env.a.user
    # Extraction status is a separate thing and stays as it was.
    assert await ix.env.statuses(ix.env.a) == ("completed", "completed")


async def test_every_space_in_use_gets_a_job_and_only_its_own_indexer(ix: Ix) -> None:
    building, retired = await ix.add_space("building"), await ix.add_space("retired")
    await ix.extract(ix.env.a)
    assert len(await ix.jobs()) == 2
    assert (await ix.claim(retired))[0] is None
    assert (await ix.claim(building))[0] is not None
    assert (await ix.claim(building))[0] is None
    assert (await ix.claim())[0] is not None


async def test_unfinished_extraction_queues_nothing(ix: Ix) -> None:
    await ix.env.enqueue(ix.env.a)
    _, token = await ix.env.must_claim()
    await ix.env.leased(token, lambda s: processing_repo.finish(s, "failed", "x"))
    assert await ix.jobs() == []


@pytest.mark.parametrize("vectors", [0, 2, 4])
async def test_completion_requires_the_exact_vector_count(ix: Ix, vectors: int) -> None:
    await ix.extract(ix.env.a)
    job, token = await ix.must_claim()
    chunks = await ix.chunks(token, job)
    await ix.leased(token, lambda s: repo.save_chunks(s, job, chunks))
    with pytest.raises(DBAPIError, match="vector count does not match"):
        await ix.leased(token, lambda s: repo.complete(s, vectors=vectors, skipped=0))
    assert await ix.jobs() == [("processing", None)]


async def test_document_without_text_completes_with_zero_chunks(ix: Ix) -> None:
    await ix.extract(ix.env.a)
    job, token = await ix.must_claim()
    assert await ix.leased(token, lambda s: repo.save_chunks(s, job, [])) == []
    await ix.leased(token, lambda s: repo.complete(s, vectors=0, skipped=0))


async def test_repeating_a_save_changes_nothing(ix: Ix) -> None:
    await ix.extract(ix.env.a)
    job, token = await ix.must_claim()
    chunks = await ix.chunks(token, job)
    first = await ix.leased(token, lambda s: repo.save_chunks(s, job, chunks))
    await ix.leased(token, lambda s: repo.abandon(s, "retry", "embedder_timeout"))
    assert (await ix.claim())[0] is None  # backing off
    await ix.due()
    again, token = await ix.must_claim()
    assert again.attempt == 2
    assert await ix.leased(token, lambda s: repo.save_chunks(s, again, chunks)) == first
    assert await ix.count("document_chunks") == 3
    assert await ix.count("document_chunk_sources") == 4
    # Same profile, different content: a chunker bug, refused instead of mixed in.
    changed = [replace(chunks[0], content="other"), *chunks[1:]]
    with pytest.raises(IntegrityError, match="uq_document_chunks_sequence"):
        await ix.leased(token, lambda s: repo.save_chunks(s, again, changed))


async def test_retries_are_bounded(ix: Ix) -> None:
    await ix.extract(ix.env.a)
    statuses = []
    for _ in range(4):
        await ix.due()
        _, token = await ix.must_claim()
        statuses.append(await ix.leased(token, lambda s: repo.abandon(s, "retry", "busy")))
    assert statuses == [JobStatus.QUEUED] * 3 + [JobStatus.FAILED]
    assert await ix.jobs() == [("failed", "busy")]
    assert await ix.request(ix.env.a) is IndexRequest.QUEUED  # an editor can start again


async def test_crash_on_last_attempt_fails_the_job(ix: Ix) -> None:
    await ix.extract(ix.env.a)
    job, _ = await ix.must_claim()
    await ix.env.sql("UPDATE embedding_jobs SET attempts = max_attempts")
    await ix.expire(job.job_id)
    assert (await ix.claim())[0] is None
    assert await ix.jobs() == [("failed", "worker_lost")]


async def test_heartbeat_stops_at_the_attempt_time_limit(ix: Ix) -> None:
    await ix.extract(ix.env.a)
    _, token = await ix.must_claim()
    await ix.env.sql("UPDATE embedding_jobs SET started_at = now() - interval '3 hours'")
    with pytest.raises(LeaseLostError):
        await ix.leased(token, lambda s: repo.heartbeat(s, 60))


async def test_new_profile_replaces_chunks_that_no_other_space_serves(ix: Ix) -> None:
    building = await ix.add_space("building")
    await ix.extract(ix.env.a)
    await ix.index()
    await ix.index(building)
    assert await ix.count("document_chunks") == 3  # both spaces share one chunk set

    async def profiles() -> set[str]:
        async with ix.env.admin.connect() as conn:
            rows = await conn.execute(text("SELECT DISTINCT chunk_profile FROM document_chunks"))
            return set(rows.scalars())

    await ix.request(ix.env.a)
    await ix.index(profile="structure-v2")
    assert await profiles() == {PROFILE, "structure-v2"}  # `building` still serves v1
    await ix.env.sql("DELETE FROM embedding_jobs WHERE space_id = :s", s=building)
    await ix.request(ix.env.a)
    await ix.index(profile="structure-v2")
    assert await profiles() == {"structure-v2"}


# ---------------------------------------------------------------- re-extraction, deletion


async def test_new_extraction_replaces_chunks_and_queues_again(ix: Ix) -> None:
    await ix.extract(ix.env.a)
    await ix.index()
    await ix.request(ix.env.a)
    old, token = await ix.must_claim()
    source = await ix.extract(ix.env.a, "new")
    assert await ix.count("document_chunks") == 0
    assert await ix.jobs() == [
        ("completed", None),
        ("cancelled", "superseded"),
        ("queued", None),
    ]
    with pytest.raises(LeaseLostError):
        await ix.leased(token, lambda s: repo.load_pages(s, old))
    job, _ = await ix.must_claim()
    assert job.source_job_id == source


async def test_finishing_extraction_waits_for_an_uncommitted_chunk_write(ix: Ix) -> None:
    """Both touch the same pages, so they must queue on the document, not deadlock."""
    await ix.extract(ix.env.a)
    job, token = await ix.must_claim()
    chunks = await ix.chunks(token, job)
    await ix.env.enqueue(ix.env.a)
    extraction, worker_token = await ix.env.must_claim()
    for number in range(1, tp.PAGES + 1):
        await ix.env.save(worker_token, extraction, tp.page(number))
    async with (
        create_session_factory(ix.engine)() as session,
        lease_transaction(session, token),
    ):
        await repo.load_pages(session, job)
        finishing = asyncio.create_task(
            ix.env.leased(worker_token, lambda s: processing_repo.finish(s, "completed"))
        )
        await asyncio.sleep(0.5)
        assert not finishing.done()
        await repo.save_chunks(session, job, chunks)
    assert await finishing == JobStatus.COMPLETED
    assert await ix.count("document_chunks") == 0
    assert await ix.jobs() == [("cancelled", "superseded"), ("queued", None)]


async def test_deletion_removes_text_at_once_and_queues_a_delayed_purge(ix: Ix) -> None:
    await ix.extract(ix.env.a)
    await ix.index()
    await ix.request(ix.env.a)
    await ix.must_claim()
    await ix.delete(ix.env.a)
    for table in ("document_chunks", "document_chunk_sources", "document_elements"):
        assert await ix.count(table) == 0
    assert await ix.jobs() == [("completed", None), ("cancelled", "document_deleted")]
    assert await ix.jobs("purge") == [("queued", None)]
    # A paused indexer may still send one batch, so the purge waits out the longest lease.
    wait = await ix.env.sql(
        "SELECT extract(epoch FROM run_after - now()) FROM embedding_jobs WHERE operation = 'purge'"
    )
    assert 600 < wait <= 660
    assert (await ix.claim())[0] is None

    await ix.due()
    job, token = await ix.must_claim()
    assert (job.operation, job.source_job_id) == (IndexOperation.PURGE, None)
    with pytest.raises(DBAPIError, match="vector count does not match"):
        await ix.leased(token, lambda s: repo.complete(s, vectors=1, skipped=0))
    await ix.leased(token, lambda s: repo.heartbeat(s, 60))
    await ix.leased(token, lambda s: repo.complete(s, vectors=0, skipped=0))
    assert await ix.jobs("purge") == [("completed", None)]


async def test_deletion_purges_every_space_that_was_started_even_if_retired(ix: Ix) -> None:
    building, untouched = await ix.add_space("building"), await ix.add_space("building")
    await ix.extract(ix.env.a)
    await ix.must_claim()
    await ix.index(building)
    await ix.env.sql("UPDATE embedding_spaces SET status = 'retired' WHERE id = :s", s=building)
    await ix.delete(ix.env.a)
    await ix.due()
    assert len(await ix.jobs("purge")) == 2
    assert (await ix.claim(building))[0] is not None
    assert (await ix.claim(untouched))[0] is None


async def test_tombstone_is_kept_until_its_vectors_are_purged(ix: Ix, tmp_path: Path) -> None:
    await ix.extract(ix.env.a)
    await ix.index()
    await ix.env.sql(
        "UPDATE documents SET status = 'deleted', deleted_at = now() - interval '200 days' "
        "WHERE id = :d",
        d=ix.env.a.doc,
    )
    storage = LocalStorageBackend(tmp_path / "s")
    assert (await reconcile(ix.env.admin, storage, apply=True)).purged == 0
    await ix.due()
    _, token = await ix.must_claim()
    await ix.leased(token, lambda s: repo.complete(s, vectors=0, skipped=0))
    assert (await reconcile(ix.env.admin, storage, apply=True)).purged == 1


# ---------------------------------------------------------------- requests ------------


async def test_requests_need_a_finished_extraction_and_an_active_space(ix: Ix) -> None:
    assert await ix.request(ix.env.a) is IndexRequest.NOT_EXTRACTED
    await ix.env.sql("UPDATE embedding_spaces SET status = 'retired'")
    await ix.extract(ix.env.a)
    assert await ix.request(ix.env.a) is IndexRequest.NO_ACTIVE_SPACE


async def test_concurrent_requests_create_one_job(ix: Ix) -> None:
    await ix.extract(ix.env.a)
    await ix.index()
    results = await asyncio.gather(*(ix.request(ix.env.a) for _ in range(8)))
    assert sorted(results) == [IndexRequest.ALREADY_ACTIVE] * 7 + [IndexRequest.QUEUED]
    assert await ix.jobs() == [("completed", None), ("queued", None)]


async def test_only_editors_of_the_workspace_can_request(ix: Ix) -> None:
    await ix.extract(ix.env.a)
    await ix.index()
    assert await ix.request(ix.env.b, ix.env.a.doc) is IndexRequest.NOT_FOUND
    assert await ix.request(ix.env.a, uuid.uuid4()) is IndexRequest.NOT_FOUND
    await ix.env.sql(
        "INSERT INTO workspace_members (workspace_id, user_id, role) VALUES (:w, :u, 'viewer')",
        w=ix.env.a.ws,
        u=ix.env.b.user,
    )
    assert await ix.request(ix.env.b, ix.env.a.doc) is IndexRequest.NOT_FOUND
    await ix.delete(ix.env.a)
    assert await ix.request(ix.env.a) is IndexRequest.NOT_FOUND
    assert await ix.jobs() == [("completed", None)]


# ---------------------------------------------------------------- lease fencing -------


async def _expired(ix: Ix, job: repo.ClaimedIndexJob) -> None:
    await ix.expire(job.job_id)


async def _taken_over(ix: Ix, job: repo.ClaimedIndexJob) -> None:
    await ix.expire(job.job_id)
    other, _ = await ix.must_claim()
    assert other.job_id == job.job_id and other.attempt == 2


async def _superseded(ix: Ix, job: repo.ClaimedIndexJob) -> None:
    await ix.extract(ix.env.a, "new")


async def _deleted(ix: Ix, job: repo.ClaimedIndexJob) -> None:
    await ix.delete(ix.env.a)


@pytest.mark.parametrize("lose", [_expired, _taken_over, _superseded, _deleted])
async def test_everything_fails_closed_after_losing_the_lease(
    ix: Ix, lose: Callable[[Ix, repo.ClaimedIndexJob], Awaitable[None]]
) -> None:
    await ix.extract(ix.env.a)
    job, token = await ix.must_claim()
    chunks = await ix.chunks(token, job)
    await lose(ix, job)
    before = await ix.jobs()
    for call in (
        lambda s: repo.load_pages(s, job),
        lambda s: repo.save_chunks(s, job, chunks),
        lambda s: repo.save_chunks(s, job, []),
        lambda s: repo.heartbeat(s, 60),
        lambda s: repo.complete(s, vectors=0, skipped=0),
        lambda s: repo.abandon(s, "retry", "x"),
        lambda s: repo.abandon(s, "failed", "x"),
    ):
        with pytest.raises(LeaseLostError):
            await ix.leased(token, call)
    assert await ix.count("document_chunks") == 0
    assert await ix.jobs() == before
    # Without the repository's own check, the database still refuses.
    for table in ("document_pages", "document_elements", "document_chunks"):
        sql = text(f"SELECT count(*) FROM {table}")  # noqa: S608
        assert (await ix.leased(token, lambda s, q=sql: s.execute(q))).scalar() == 0


async def test_racing_indexers_never_share_a_job(ix: Ix) -> None:
    await ix.extract(ix.env.a)
    await ix.extract(ix.env.b)
    claims = await asyncio.gather(*(ix.claim() for _ in range(8)))
    got = [job.document_id for job, _ in claims if job]
    assert sorted(got) == sorted([ix.env.a.doc, ix.env.b.doc])


async def test_lease_opens_only_its_own_extraction(ix: Ix) -> None:
    await ix.extract(ix.env.a)
    await ix.extract(ix.env.b)
    one, token = await ix.must_claim()
    two, other_token = await ix.must_claim()
    mine = await ix.chunks(token, one)
    foreign = await ix.chunks(other_token, two)
    for table in ("document_pages", "document_elements"):
        sql = text(f"SELECT DISTINCT document_id FROM {table}")  # noqa: S608
        seen = await ix.leased(token, lambda s, q=sql: s.execute(q))
        assert list(seen.scalars()) == [one.document_id]
    with pytest.raises(ValueError, match="leased extraction"):
        await ix.leased(token, lambda s: repo.save_chunks(s, one, foreign))
    with pytest.raises(LeaseLostError):
        await ix.leased(token, lambda s: repo.save_chunks(s, two, foreign))

    # Raw SQL, bypassing the repository.
    ids = await ix.leased(token, lambda s: repo.save_chunks(s, one, mine))
    insert_chunk = (
        "INSERT INTO document_chunks (id, workspace_id, document_id, source_job_id, "
        "first_page_id, chunk_profile, sequence, page_start, page_end, kind, section_path, "
        "content, token_count, content_sha256) SELECT gen_random_uuid(), :w, :d, :s, "
        ":p, :profile, 99, 1, 1, 'text', '{}', 'x', 1, sha256('x')"
    )
    pages = {
        d: await ix.env.sql("SELECT id FROM document_pages WHERE document_id = :d LIMIT 1", d=d)
        for d in (one.document_id, two.document_id)
    }

    def row(job: repo.ClaimedIndexJob, **change: Any) -> dict[str, Any]:
        return {
            "w": job.workspace_id,
            "d": job.document_id,
            "s": job.source_job_id,
            "p": pages[job.document_id],
            "profile": PROFILE,
            **change,
        }

    attacks: list[tuple[str, dict[str, Any], str]] = [
        (insert_chunk, row(two), "row-level security"),
        (insert_chunk, row(one, profile="other"), "row-level security"),
        (insert_chunk, row(one, w=two.workspace_id), "foreign key"),
        (insert_chunk, row(one, d=two.document_id), "foreign key"),
        (insert_chunk, row(one, p=pages[two.document_id]), "foreign key"),
        (
            "INSERT INTO document_chunk_sources (chunk_id, ordinal, element_id, source_job_id, "
            "document_id, workspace_id) VALUES (:c, 50, :e, :s, :d, :w)",
            {
                "c": ids[0],
                "e": foreign[0].sources[0].element_id,
                "s": one.source_job_id,
                "d": one.document_id,
                "w": one.workspace_id,
            },
            "foreign key",
        ),
    ]
    for sql, params, message in attacks:
        with pytest.raises(DBAPIError, match=message):
            await ix.leased(token, lambda s, q=sql, v=params: s.execute(text(q), v))
    await ix.leased(token, lambda s: s.execute(text(insert_chunk), row(one)))  # control


async def test_tokens_do_not_cross_transactions_or_job_kinds(ix: Ix) -> None:
    await ix.extract(ix.env.a)
    _, token = await ix.must_claim()
    await ix.env.enqueue(ix.env.b)
    _, worker_token = await ix.env.must_claim()
    count = text("SELECT count(*) FROM document_pages")
    async with ix.engine.connect() as conn:
        async with conn.begin():
            await conn.execute(text("SELECT set_config('app.lease_token', :t, true)"), {"t": token})
            assert (await conn.execute(count)).scalar() == tp.PAGES
        async with conn.begin():
            assert (await conn.execute(count)).scalar() == 0
    assert (await ix.leased(worker_token, lambda s: s.execute(count))).scalar() == 0
    assert (await ix.env.leased(token, lambda s: s.execute(count))).scalar() == 0


async def test_only_token_hashes_are_stored(ix: Ix) -> None:
    await ix.extract(ix.env.a)
    _, token = await ix.must_claim()
    stored = await ix.env.sql(
        "SELECT string_agg(j::text, '') || encode(string_agg(lease_token_hash, ''), 'escape') "
        "FROM embedding_jobs j"
    )
    assert token not in stored
    # The app role cannot read lease columns, so the ORM must never ask for them.
    jobs = await ix.as_app(ix.env.a, lambda s: s.execute(select(EmbeddingJob)))
    assert len(list(jobs.scalars())) == 1


# ---------------------------------------------------------------- tenant isolation ----


async def test_chunks_and_jobs_are_isolated_between_tenants(ix: Ix) -> None:
    await ix.extract(ix.env.a)
    await ix.index()
    for table, expected in (
        ("embedding_jobs", 1),
        ("document_chunks", 3),
        ("document_chunk_sources", 4),
    ):
        sql = text(f"SELECT count(*) FROM {table}")  # noqa: S608
        assert (await ix.as_app(ix.env.a, lambda s, q=sql: s.execute(q))).scalar() == expected
        assert (await ix.as_app(ix.env.b, lambda s, q=sql: s.execute(q))).scalar() == 0
    assert await ix.as_app(ix.env.b, lambda s: repo.latest_job(s, ix.env.a.doc)) is None


# ---------------------------------------------------------------- least privilege -----

_CLAIM = "SELECT * FROM indexer_claim_job(repeat('x', 43), 60, gen_random_uuid(), 'p')"
_INTERNAL = [
    "SELECT embedding_close_active(gen_random_uuid(), 'x')",
    "SELECT embedding_enqueue(gen_random_uuid(), gen_random_uuid(), gen_random_uuid(), NULL)",
    "UPDATE embedding_spaces SET status = 'retired'",
    "INSERT INTO embedding_spaces (id) VALUES (gen_random_uuid())",
    "UPDATE embedding_jobs SET status = 'completed'",
    "INSERT INTO embedding_jobs (id) VALUES (gen_random_uuid())",
    "DELETE FROM embedding_jobs",
    "SELECT lease_token_hash FROM embedding_jobs",
    "UPDATE document_chunks SET content = 'x'",
    "DELETE FROM document_chunks",
    "UPDATE document_chunk_sources SET ordinal = 1",
    "DELETE FROM document_chunk_sources",
    "TRUNCATE document_chunks",
]


@pytest.mark.parametrize(
    "sql",
    [
        *_INTERNAL,
        "SELECT * FROM embedding_jobs",
        "SELECT * FROM documents",
        "SELECT * FROM processing_jobs",
        "SELECT * FROM processing_attempts",
        "SELECT * FROM users",
        "SELECT * FROM workspace_members",
        "SELECT * FROM auth_sessions",
        "SELECT * FROM refresh_tokens",
        "SELECT * FROM document_events",
        "INSERT INTO document_pages (id) VALUES (gen_random_uuid())",
        "UPDATE document_elements SET text = 'x'",
        "DELETE FROM document_pages",
        "SELECT * FROM broker_resolve_input('x')",
        "SELECT worker_leased_job_id()",
        "SELECT * FROM worker_claim_job('w', repeat('x', 43), 60, 'p', NULL, 'v')",
        "SELECT app_request_indexing(gen_random_uuid())",
        "SELECT app_cancel_processing(gen_random_uuid())",
        "CREATE TABLE evil (x int)",
    ],
)
async def test_indexer_role_privileges_are_minimal(indexer_engine: AsyncEngine, sql: str) -> None:
    await tp._denied(indexer_engine, sql)


@pytest.mark.parametrize(
    "sql",
    [
        *_INTERNAL,
        "INSERT INTO document_chunks (id) VALUES (gen_random_uuid())",
        "INSERT INTO document_chunk_sources (ordinal) VALUES (1)",
        "SELECT * FROM indexer_leased_source()",
        "SELECT indexer_heartbeat(60)",
        "SELECT indexer_finish_job('failed', 'x', NULL, NULL)",
        _CLAIM,
    ],
)
async def test_app_role_cannot_run_or_forge_indexing(app_engine: AsyncEngine, sql: str) -> None:
    await tp._denied(app_engine, sql)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM embedding_spaces",
        "SELECT * FROM embedding_jobs",
        "SELECT * FROM document_chunks",
        "SELECT * FROM document_chunk_sources",
        "SELECT * FROM indexer_leased_source()",
        "SELECT app_request_indexing(gen_random_uuid())",
        _CLAIM,
    ],
)
async def test_other_roles_gain_nothing(
    worker_engine: AsyncEngine, broker_engine: AsyncEngine, sql: str
) -> None:
    await tp._denied(worker_engine, sql)
    await tp._denied(broker_engine, sql)


# ---------------------------------------------------------------- configuration, limits


async def test_space_identity_is_fixed_and_only_one_is_active(ix: Ix) -> None:
    for change in (
        "model_id = 'x'",
        "model_revision = 'x'",
        "dimension = 3",
        "encoding_version = 'x'",
        "collection = 'x'",
        "id = gen_random_uuid()",
    ):
        with pytest.raises(DBAPIError, match="identity of an embedding space"):
            await ix.env.sql(f"UPDATE embedding_spaces SET {change}")  # noqa: S608
    with pytest.raises(IntegrityError, match="uq_embedding_spaces_active"):
        await ix.add_space("active")
    await ix.env.sql("UPDATE embedding_spaces SET status = 'retired'")
    await ix.add_space("active")


@pytest.mark.parametrize(
    "change",
    [
        {"content": ""},
        {"content": "x" * 32_001},
        {"token_count": 0},
        {"section_path": ["x"] * 7},
        {"section_path": ["x" * 16_001]},
    ],
)
async def test_invalid_chunks_are_rejected_whole(ix: Ix, change: dict[str, Any]) -> None:
    await ix.extract(ix.env.a)
    job, token = await ix.must_claim()
    chunks = await ix.chunks(token, job)
    bad = [*chunks[:-1], replace(chunks[-1], **change)]
    with pytest.raises(IntegrityError):
        await ix.leased(token, lambda s: repo.save_chunks(s, job, bad))
    assert await ix.count("document_chunks") == 0


@pytest.mark.parametrize(
    "change",
    [{"token": "short"}, {"lease_s": 5}, {"lease_s": 601}, {"chunk_profile": "Bad Profile"}],
)
async def test_claim_arguments_are_validated(
    indexer_engine: AsyncEngine, change: dict[str, Any]
) -> None:
    good = {
        "token": secrets.token_urlsafe(32),
        "lease_s": 60,
        "space_id": uuid.uuid4(),
        "chunk_profile": PROFILE,
    }
    with pytest.raises(DBAPIError, match="invalid claim arguments"):
        async with create_session_factory(indexer_engine)() as session, session.begin():
            await repo.claim(session, **{**good, **change})
