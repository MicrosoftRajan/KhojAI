"""The indexing pipeline, operations and API against real Postgres (as the real roles) and a
real, disposable Qdrant. Only the embedding model is fake."""

from __future__ import annotations

import asyncio
import logging
import os
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

import pytest
from qdrant_client import AsyncQdrantClient, models
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.db.models import ElementKind, EmbeddingSpace, PageStatus
from app.db.repositories import processing as processing_repo
from app.db.repositories.processing import ElementData, PageData
from app.db.session import create_session_factory
from app.services.embeddings.base import Embedding, EmbeddingError
from app.services.embeddings.fake import FAKE_SPEC, FakeEmbeddingProvider
from app.services.indexing import operations as ops
from app.services.indexing.pipeline import IndexingPipeline
from app.services.vectorstore.chunk_index import (
    ChunkIndex,
    ChunkPoint,
    VectorStoreError,
    create_collection,
)
from tests.integration import test_indexing as ti
from tests.integration import test_processing as tp
from tests.integration.conftest import ApiFactory
from tests.integration.test_documents import World, _world
from tests.integration.test_processing_api import add, call, code, extract
from tests.unit.test_chunking import COUNTER

pytestmark = pytest.mark.integration

env = tp.env
app_engine = tp.app_engine
worker_engine = tp.worker_engine
indexer_engine = ti.indexer_engine

CANARY = "canary-गोपनीय-vector"


class Embedder(FakeEmbeddingProvider):
    def __init__(self) -> None:
        self.texts: list[str] = []
        self.before: Callable[[int], Awaitable[None]] | None = None  # called with batch number
        self.batches = 0

    async def embed_documents(self, texts: Sequence[str]) -> list[Embedding]:
        self.batches += 1
        if self.before:
            await self.before(self.batches)
        self.texts += texts
        return await super().embed_documents(texts)


@pytest.fixture
async def qdrant() -> AsyncIterator[AsyncQdrantClient]:
    client = AsyncQdrantClient(
        url=os.environ["PATRAMIQ_IT_QDRANT_URL"],
        api_key=os.environ["PATRAMIQ_IT_QDRANT_KEY"],
        prefer_grpc=False,
        check_compatibility=False,
    )
    yield client
    for c in (await client.get_collections()).collections:
        await client.delete_collection(c.name)
    await client.close()


@dataclass
class Rig:
    env: tp.Env
    qdrant: AsyncQdrantClient
    engine: AsyncEngine
    space: ops.Space
    embedder: Embedder = field(default_factory=Embedder)

    @property
    def index(self) -> ChunkIndex:
        return ChunkIndex(self.qdrant, self.space.collection, FAKE_SPEC.dimension)

    def pipeline(self, index: Any = None, embedder: Any = None) -> IndexingPipeline:
        def open_index(space: EmbeddingSpace) -> ChunkIndex:
            return index or ChunkIndex(self.qdrant, space.collection, space.dimension)

        return IndexingPipeline(
            create_session_factory(self.engine), COUNTER, embedder or self.embedder, open_index, 60
        )

    async def extract(self, t: tp.Tenant, sections: int = 3, mark: str = "one") -> None:
        """A finished two-page extraction whose every section becomes one chunk."""
        await self.env.enqueue(t)
        job, token = await self.env.must_claim()
        for number in (1, 2):
            elements = [
                e
                for i in range(sections)
                for e in (
                    ElementData(ElementKind.HEADING, f"{mark} {number}.{i}", heading_level=1),
                    ElementData(ElementKind.PARAGRAPH, f"{CANARY} {mark} para {number} {i}"),
                )
            ]
            await self.env.save(token, job, PageData(number, PageStatus.COMPLETED, elements))
        await self.env.leased(token, lambda s: processing_repo.finish(s, "completed"))

    async def points(self, t: tp.Tenant) -> set[uuid.UUID]:
        return set(await self.index.points(t.ws, t.doc))

    async def chunks(self, t: tp.Tenant) -> set[uuid.UUID]:
        async with self.env.admin.connect() as conn:
            sql = "SELECT id FROM document_chunks WHERE document_id = :d"
            return set((await conn.execute(text(sql), {"d": t.doc})).scalars())

    async def job(self) -> tuple[Any, ...]:
        sql = "SELECT status, attempts, error_code FROM embedding_jobs ORDER BY created_at DESC"
        async with self.env.admin.connect() as conn:
            return tuple((await conn.execute(text(sql + " LIMIT 1"))).one())

    async def due(self) -> None:
        await self.env.sql("UPDATE embedding_jobs SET run_after = now() WHERE status = 'queued'")

    async def delete(self, t: tp.Tenant) -> None:
        await self.env.sql(
            "UPDATE documents SET status = 'deleting', deleted_at = now() WHERE id = :d", d=t.doc
        )


@pytest.fixture
async def rig(env: tp.Env, indexer_engine: AsyncEngine, qdrant: AsyncQdrantClient) -> Rig:
    space = await ops.create_space(env.admin, qdrant, "fake", FAKE_SPEC)
    await ops.activate(env.admin, space.slug)
    return Rig(env, qdrant, indexer_engine, space)


# ---------------------------------------------------------------- pipeline -------------


async def test_extraction_is_indexed(rig: Rig, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG, logger="patramiq")
    a = rig.env.a
    await rig.extract(a, sections=20)
    assert await rig.pipeline().run_once() is True
    assert await rig.job() == ("completed", 1, None)
    assert await rig.points(a) == await rig.chunks(a) and len(await rig.points(a)) == 40
    assert rig.embedder.batches == 3 and len(rig.embedder.texts) == 40
    assert await rig.pipeline().run_once() is False

    records, _ = await rig.qdrant.scroll(
        rig.space.collection,
        scroll_filter=models.Filter(
            must=[
                models.FieldCondition(key="workspace_id", match=models.MatchValue(value=str(a.ws)))
            ]
        ),
        limit=256,
    )
    assert set(records[0].payload or {}) == {
        "workspace_id", "document_id", "chunk_id", "source_job_id", "space_id", "chunk_profile",
        "sequence", "page_start", "page_end", "kind",
    }  # fmt: skip
    assert CANARY not in str(records)
    assert "index_job_finished" in caplog.text and CANARY not in caplog.text


async def test_document_without_text_is_complete_with_no_vectors(rig: Rig) -> None:
    await rig.extract(rig.env.a, sections=0)
    await rig.pipeline().run_once()
    assert await rig.job() == ("completed", 1, None)
    assert await rig.points(rig.env.a) == set() and rig.embedder.batches == 0


class Failing(ChunkIndex):
    """Real index that fails at the n-th write."""

    def __init__(self, real: ChunkIndex, fail_at: int, after: bool) -> None:
        super().__init__(real._client, real._collection, real._dimension)
        self.left, self.after = fail_at, after

    async def _write(self, write: Callable[[], Awaitable[None]]) -> None:
        self.left -= 1
        if self.left == 0 and not self.after:
            raise VectorStoreError("vector_store_unavailable")
        await write()
        if self.left == 0:
            raise VectorStoreError("vector_store_unavailable")  # stored, but the reply was lost

    async def upsert(self, points: Sequence[ChunkPoint]) -> None:
        await self._write(lambda: ChunkIndex.upsert(self, points))

    async def delete(self, ids: Sequence[uuid.UUID]) -> None:
        await self._write(lambda: ChunkIndex.delete(self, ids))


@pytest.mark.parametrize("after", [False, True])
@pytest.mark.parametrize("step", [1, 2, 3, 4])
async def test_retry_after_any_failed_write_fills_only_the_gaps(
    rig: Rig, step: int, after: bool
) -> None:
    a = rig.env.a
    await rig.extract(a, sections=2, mark="old")
    await rig.pipeline().run_once()
    await rig.extract(a, sections=20, mark="new")  # 3 upserts, then 1 delete of old vectors
    rig.embedder.texts.clear()
    await rig.pipeline(Failing(rig.index, step, after)).run_once()
    assert (await rig.job())[0::2] == ("queued", "vector_store_unavailable")
    assert await rig.pipeline().run_once() is False  # backing off
    before = len(await rig.points(a) & await rig.chunks(a))

    await rig.due()
    rig.embedder.texts.clear()
    await rig.pipeline().run_once()
    assert await rig.job() == ("completed", 2, None)
    assert await rig.points(a) == await rig.chunks(a) and len(await rig.points(a)) == 40
    assert len(rig.embedder.texts) == 40 - before  # nothing was embedded twice


@pytest.mark.parametrize("cause", ["takeover", "delete", "reextract"])
async def test_nothing_is_written_after_losing_the_lease(rig: Rig, cause: str) -> None:
    a = rig.env.a
    await rig.extract(a, sections=20)
    writes: list[int] = []

    class Watching(ChunkIndex):
        async def upsert(self, points: Sequence[ChunkPoint]) -> None:
            writes.append(len(points))
            await super().upsert(points)

    async def lose(batch: int) -> None:
        if batch != 2:
            return
        if cause == "delete":
            await rig.delete(a)
        elif cause == "reextract":
            await rig.extract(a, sections=1, mark="new")
        else:
            await rig.env.sql("UPDATE embedding_jobs SET lease_expires_at = now() - interval '1 s'")

    rig.embedder.before = lose
    watching = Watching(rig.qdrant, rig.space.collection, FAKE_SPEC.dimension)
    assert await rig.pipeline(watching).run_once() is True
    assert writes == [16]  # the first batch only
    rig.embedder.before = None

    await rig.env.sql(
        "UPDATE embedding_jobs SET run_after = now(), updated_at = now() WHERE status = 'queued'"
    )
    await rig.pipeline().run_once()
    if cause == "delete":
        assert await rig.points(a) == set()  # the purge removed the first batch
    assert await rig.points(a) == await rig.chunks(a)
    assert (await rig.job())[0] == "completed"


async def test_nothing_is_deleted_after_losing_the_lease(rig: Rig) -> None:
    a = rig.env.a
    await rig.extract(a, mark="old")
    await rig.pipeline().run_once()
    old = await rig.points(a)
    await rig.extract(a, mark="new")

    class Losing(ChunkIndex):
        async def upsert(self, points: Sequence[ChunkPoint]) -> None:
            await super().upsert(points)  # the last batch: only outdated vectors are left
            await rig.env.sql(
                "UPDATE embedding_jobs SET lease_expires_at = now() - interval '1 s' "
                "WHERE status = 'processing'"
            )

    losing = Losing(rig.qdrant, rig.space.collection, FAKE_SPEC.dimension)
    assert await rig.pipeline(losing).run_once() is True
    assert old < await rig.points(a)  # another worker may own the job: nothing was removed
    await rig.pipeline().run_once()
    assert await rig.points(a) == await rig.chunks(a) and (await rig.job())[0] == "completed"


async def test_writes_that_qdrant_only_claims_to_have_done_are_noticed(rig: Rig) -> None:
    class Lying(ChunkIndex):
        async def upsert(self, points: Sequence[ChunkPoint]) -> None:
            await super().upsert(points[1:])

        async def delete(self, ids: Sequence[uuid.UUID]) -> None: ...

    a = rig.env.a
    lying = Lying(rig.qdrant, rig.space.collection, FAKE_SPEC.dimension)
    await rig.extract(a)
    await rig.pipeline(lying).run_once()
    assert await rig.job() == ("queued", 1, "vector_mismatch")
    await rig.due()
    await rig.pipeline().run_once()
    await rig.delete(a)
    await rig.due()
    await rig.pipeline(lying).run_once()
    assert await rig.job() == ("queued", 1, "vector_mismatch")  # not reported as purged


async def test_deletion_purges_only_that_document(rig: Rig) -> None:
    a, b = rig.env.a, rig.env.b
    for t in (a, b):
        await rig.extract(t)
        await rig.pipeline().run_once()
    await rig.delete(a)
    assert await rig.pipeline().run_once() is False  # waits until no old lease can be alive
    await rig.due()
    assert await rig.pipeline().run_once() is True
    assert await rig.points(a) == set() and len(await rig.points(b)) == 6


async def test_foreign_vectors_of_the_document_are_removed(rig: Rig) -> None:
    a, b = rig.env.a, rig.env.b
    await rig.extract(b)
    await rig.pipeline().run_once()
    planted = _point(a, uuid.uuid4(), rig.space.id)
    await rig.index.upsert([planted])
    await rig.extract(a)
    await rig.pipeline().run_once()
    assert await rig.points(a) == await rig.chunks(a) and len(await rig.points(b)) == 6


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (EmbeddingError("embedding_too_long", retryable=False), ("failed", 1)),
        (EmbeddingError("embedder_unavailable", retryable=True), ("queued", 1)),
        (KeyError(CANARY), ("queued", 1)),
    ],
)
async def test_embedding_errors(
    rig: Rig, error: Exception, expected: tuple[str, int], caplog: pytest.LogCaptureFixture
) -> None:
    async def fail(_: int) -> None:
        raise error

    rig.embedder.before = fail
    await rig.extract(rig.env.a)
    await rig.pipeline().run_once()
    status, attempts, reason = await rig.job()
    assert (status, attempts) == expected
    assert reason == getattr(error, "code", "internal_error")


async def test_parallel_indexers_do_each_job_once(rig: Rig) -> None:
    docs = []
    for _ in range(5):
        t = replace(rig.env.a, doc=await rig.env.add_document(rig.env.a))
        await rig.extract(t)
        docs.append(t)

    async def drain() -> int:
        n = 0
        while await rig.pipeline().run_once():
            n += 1
        return n

    assert sum(await asyncio.gather(*(drain() for _ in range(3)))) == 5
    assert len(rig.embedder.texts) == 30
    for t in docs:
        assert await rig.points(t) == await rig.chunks(t)


# ---------------------------------------------------------------- isolation ------------


def _point(t: tp.Tenant, chunk: uuid.UUID, space: uuid.UUID, **kw: Any) -> ChunkPoint:
    vector = [1.0] + [0.0] * (FAKE_SPEC.dimension - 1)
    values: dict[str, Any] = {
        "chunk_id": chunk, "workspace_id": t.ws, "document_id": t.doc,
        "source_job_id": uuid.uuid4(), "space_id": space, "chunk_profile": "p", "sequence": 0,
        "page_start": 1, "page_end": 1, "kind": "text", "vector": vector, **kw,
    }  # fmt: skip
    return ChunkPoint(**values)


async def test_search_never_leaves_the_workspace_or_the_documents(rig: Rig) -> None:
    a, b = rig.env.a, rig.env.b
    for t in (a, b):  # identical content in both workspaces
        await rig.extract(t)
        await rig.pipeline().run_once()
    query = (await rig.embedder.embed_query("one para 1 1")).vector
    hits = await rig.index.search(a.ws, [a.doc], query, 30)
    assert {h.chunk_id for h in hits} == await rig.chunks(a) and len(hits) == 6
    assert [h.score for h in hits] == sorted((h.score for h in hits), reverse=True)
    assert await rig.index.search(a.ws, [b.doc], query, 30) == []
    assert await rig.index.search(b.ws, [a.doc], query, 30) == []
    assert await rig.index.search(a.ws, [], query, 30) == []
    with pytest.raises(VectorStoreError, match="vector_dimension"):
        await rig.index.search(a.ws, [a.doc], [1.0], 30)


async def test_unprotected_collection_is_refused(qdrant: AsyncQdrantClient) -> None:
    vectors = models.VectorParams(size=64, distance=models.Distance.COSINE)
    await qdrant.create_collection("bare", vectors_config=vectors)
    with pytest.raises(VectorStoreError, match="misconfigured"):
        await create_collection(qdrant, "bare", 64)
    await create_collection(qdrant, "good", 64)
    await create_collection(qdrant, "good", 64)  # repeatable
    for weaker in ({"require_tenant_filter": False}, {"enabled": False}):
        await create_collection(qdrant, "weak", 64)
        await qdrant.update_collection("weak", strict_mode_config=models.StrictModeConfig(**weaker))
        with pytest.raises(VectorStoreError, match="misconfigured"):
            await ChunkIndex(qdrant, "weak", 64).verify()
        await qdrant.delete_collection("weak")
    with pytest.raises(VectorStoreError, match="misconfigured"):
        await create_collection(qdrant, "good", 32)


async def test_indexer_ignores_spaces_of_other_models(rig: Rig) -> None:
    class Other(Embedder):
        spec = replace(FAKE_SPEC, model_revision="2")

    await rig.extract(rig.env.a)
    assert await rig.pipeline(embedder=Other()).run_once() is False
    assert (await rig.job())[0] == "queued"


# ---------------------------------------------------------------- operations -----------


async def test_space_switch_and_rollback(rig: Rig) -> None:
    a, admin = rig.env.a, rig.env.admin
    await rig.extract(a)
    await rig.pipeline().run_once()
    new = await ops.create_space(admin, rig.qdrant, "fake", FAKE_SPEC, version=2)
    with pytest.raises(ops.OperationError, match="1 documents are not indexed"):
        await ops.activate(admin, new.slug)
    assert await ops.backfill(admin, new.slug) == 1
    assert await ops.backfill(admin, new.slug) == 0
    await rig.pipeline().run_once()
    assert await ops.activate(admin, new.slug) == 0
    states = {s.slug: (s.status, m) for s, m in await ops.list_spaces(admin)}
    assert states == {"fake-v1": ("building", 0), "fake-v2": ("active", 0)}

    # New documents go to both, so going back needs no repair.
    t = replace(a, doc=await rig.env.add_document(a))
    await rig.extract(t)
    assert await rig.pipeline().run_once() and await rig.pipeline().run_once()
    assert await ops.activate(admin, "fake-v1") == 0

    with pytest.raises(ops.OperationError, match="activate another"):
        await ops.retire(admin, "fake-v1")
    await ops.retire(admin, "fake-v2")
    for refused in (ops.activate, ops.backfill):
        with pytest.raises(ops.OperationError, match="retired"):
            await refused(admin, "fake-v2")
    # A retired space takes no documents, but still loses the vectors of deleted ones.
    await rig.delete(t)
    await rig.due()
    while await rig.pipeline().run_once():
        pass
    old = ChunkIndex(rig.qdrant, new.collection, FAKE_SPEC.dimension)
    assert await old.points(t.ws, t.doc) == {} and await rig.points(t) == set()


async def test_same_version_with_another_revision_is_refused(rig: Rig) -> None:
    other = replace(FAKE_SPEC, model_revision="2")
    with pytest.raises(ops.OperationError, match="new version"):
        await ops.create_space(rig.env.admin, rig.qdrant, "fake", other)


async def test_reconcile_repairs_both_directions(rig: Rig) -> None:
    a, b = rig.env.a, rig.env.b
    for t in (a, b):
        await rig.extract(t)
        await rig.pipeline().run_once()
    slug, admin = rig.space.slug, rig.env.admin
    clean = await ops.reconcile_index(admin, rig.qdrant, slug, apply=False)
    assert clean == ops.IndexReport()

    lost = sorted(await rig.points(a))[:2]
    await rig.index.delete(lost)
    orphan = _point(a, uuid.uuid4(), rig.space.id)
    stolen = _point(a, sorted(await rig.points(b))[0], rig.space.id)  # b's chunk, tagged a
    nobody = replace(a, ws=uuid.uuid4())
    await rig.index.upsert([orphan, stolen, _point(nobody, uuid.uuid4(), rig.space.id)])
    await rig.env.sql(
        "INSERT INTO embedding_jobs (id, document_id, workspace_id, space_id, operation, status, "
        "finished_at) VALUES (gen_random_uuid(), :d, :w, :s, 'purge', 'failed', now())",
        d=await rig.env.add_document(b), w=b.ws, s=rig.space.id,
    )  # fmt: skip

    expected = ops.IndexReport(orphans=2, incomplete=2, failed_purges=1, unattributed=1)
    assert await ops.reconcile_index(admin, rig.qdrant, slug, apply=False) == expected
    assert await ops.reconcile_index(admin, rig.qdrant, slug, apply=False) == expected  # dry

    await ops.reconcile_index(admin, rig.qdrant, slug, apply=True)
    while await rig.pipeline().run_once():
        pass
    for t in (a, b):
        assert await rig.points(t) == await rig.chunks(t)
    left = await ops.reconcile_index(admin, rig.qdrant, slug, apply=False)
    assert left == ops.IndexReport(unattributed=1)


# ---------------------------------------------------------------- API ------------------


@pytest.fixture
async def world(rig: Rig, api_factory: ApiFactory) -> World:
    return await _world(await api_factory(index_max_per_hour=3))


async def test_index_endpoints(world: World, rig: Rig) -> None:
    doc = await add(world, pages=1)
    assert (await call(world.viewer, doc, "/index")).json()["status"] == "not_started"
    assert code(await call(world.editor, doc, "/index", "POST")) == "not_processed"

    await call(world.editor, doc, "/process", "POST")
    await extract(rig.env.worker)
    assert (await call(world.viewer, doc, "/index")).json()["status"] == "queued"  # by itself
    r = await call(world.editor, doc, "/index", "POST")
    assert r.status_code == 202 and r.json()["status"] == "queued"
    assert await rig.env.sql("SELECT count(*) FROM embedding_jobs") == 1
    await rig.pipeline().run_once()
    done = (await call(world.viewer, doc, "/index")).json()
    assert done["status"] == "completed" and done["chunk_count"] >= 1
    for internal in ("space", "fake", "collection", "lease", "source"):
        assert internal not in str(done)

    for method, write in (("GET", False), ("POST", True)):
        path = f"/api/v1/documents/{doc}/index"
        assert (await world.api.client().request(method, path)).status_code == 401
        assert (await call(world.outsider, doc, "/index", method)).status_code == 404
        viewer = await call(world.viewer, doc, "/index", method)
        assert viewer.status_code == (403 if write else 200)


async def test_index_limit_holds_under_parallel_requests(world: World, rig: Rig) -> None:
    docs = []
    for i in range(6):
        docs.append(await add(world, 1, salt=bytes([i])))
        await call(world.editor, docs[-1], "/process", "POST")
        await extract(rig.env.worker)
        await rig.pipeline().run_once()
    replies = await asyncio.gather(*(call(world.editor, d, "/index", "POST") for d in docs))
    assert sorted(r.status_code for r in replies) == [202] * 3 + [429] * 3
    queued = "SELECT count(*) FROM embedding_jobs WHERE status = 'queued'"
    assert await rig.env.sql(queued) == 3  # refused requests left nothing behind
    kinds = "SELECT count(*) FROM document_events WHERE kind = 'index_throttled'"
    assert await rig.env.sql(kinds) == 3


async def test_indexing_without_a_space_is_unavailable(world: World, rig: Rig) -> None:
    doc = await add(world, pages=1)
    await call(world.editor, doc, "/process", "POST")
    await extract(rig.env.worker)
    await rig.env.sql("UPDATE embedding_spaces SET status = 'building'")
    r = await call(world.editor, doc, "/index", "POST")
    assert r.status_code == 503 and code(r) == "indexing_unavailable"
