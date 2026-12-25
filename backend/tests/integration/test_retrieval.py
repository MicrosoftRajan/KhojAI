"""Hybrid retrieval against real Postgres (as the API's own role) and a real, disposable Qdrant.
Only the embedding model is fake: texts that share words are similar."""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import Any

import pytest
from qdrant_client import AsyncQdrantClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import NotFoundError
from app.db.models import ElementKind, PageStatus
from app.db.repositories import processing as processing_repo
from app.db.repositories import search as search_repo
from app.db.repositories.processing import ElementData, PageData
from app.db.session import create_session_factory
from app.db.tenancy import tenant_transaction
from app.services.embeddings.base import Embedding, EmbeddingError
from app.services.embeddings.fake import FAKE_SPEC, FakeEmbeddingProvider
from app.services.rag.query import QuestionError, prepare
from app.services.rag.retrieval import CANDIDATES, Retrieval, Retriever, SearchUnavailableError
from app.services.vectorstore.chunk_index import ChunkPoint, index_opener
from tests.integration import test_index_pipeline as tip
from tests.integration import test_processing as tp

pytestmark = pytest.mark.integration

env = tip.env
app_engine = tip.app_engine
worker_engine = tip.worker_engine
indexer_engine = tip.indexer_engine
qdrant = tip.qdrant
rig = tip.rig

QUESTION = "casual leave limit 1,00,000"
POLICY = ("Casual leave limit is twelve days", "Travel allowance grade ₹1,00,000", "Office hours")


class Embedder(FakeEmbeddingProvider):
    """Runs ``before`` once per question: something that happens during the search."""

    def __init__(self, before: Callable[[], Awaitable[Any]] | None = None) -> None:
        self.before = before

    async def embed_query(self, text: str) -> Embedding:
        if self.before:
            await self.before()
        return await super().embed_query(text)


@dataclass
class Search:
    rig: tip.Rig

    async def add(self, t: tp.Tenant, *contents: str) -> None:
        """Extracts and indexes ``t.doc``: one section, and so one chunk, per text."""
        await self.extract(t, *contents)
        assert await self.rig.pipeline().run_once()
        assert (await self.rig.job())[0] == "completed"

    async def extract(self, t: tp.Tenant, *contents: str) -> None:
        env = self.rig.env
        await env.enqueue(t)
        job, token = await env.must_claim()
        elements = [
            e
            for i, content in enumerate(contents)
            for e in (
                ElementData(ElementKind.HEADING, f"Part{i}", heading_level=1),
                ElementData(ElementKind.PARAGRAPH, content),
            )
        ]
        await env.save(token, job, PageData(1, PageStatus.COMPLETED, elements))
        await env.save(token, job, PageData(2, PageStatus.COMPLETED, []))
        await env.leased(token, lambda s: processing_repo.finish(s, "completed"))

    async def ask(
        self,
        t: tp.Tenant,
        question: str = QUESTION,
        docs: list[uuid.UUID] | None = None,
        *,
        ws: uuid.UUID | None = None,
        embedder: Any = None,
        client: Any = None,
    ) -> Retrieval:
        retriever = Retriever(embedder or Embedder(), index_opener(client or self.rig.qdrant))
        async with create_session_factory(self.rig.env.app)() as session:
            return await retriever.retrieve(session, t.user, ws or t.ws, prepare(question), docs)

    async def plant(self, t: tp.Tenant, chunk: uuid.UUID, near: str = QUESTION) -> None:
        """A vector next to the question, tagged as a chunk of ``t.doc``."""
        vector = (await FakeEmbeddingProvider().embed_query(near)).vector
        point: ChunkPoint = tip._point(t, chunk, self.rig.space.id, vector=vector)
        await self.rig.index.upsert([point])


@pytest.fixture
def search(rig: tip.Rig) -> Search:
    return Search(rig)


def texts(found: Retrieval) -> list[str]:
    return [c.passage.content for c in found.candidates]


async def test_both_searches_contribute(search: Search, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG, logger="patramiq")
    a = search.rig.env.a
    await search.add(a, *POLICY)
    found = await search.ask(a)
    leave, amount, hours = found.candidates
    # First by meaning and second by words beats first by words (the exact amount) and third.
    assert "Casual leave" in leave.passage.content
    assert (leave.semantic_rank, leave.keyword_rank) == (1, 2)
    assert "₹1,00,000" in amount.passage.content and amount.keyword_rank == 1
    assert hours.keyword_rank is None and hours.semantic_rank  # found by semantic search only
    assert found.searched == [a.doc] and found.not_searched == [] and found.dropped == 0
    p = amount.passage
    assert (p.workspace_id, p.document_id, p.page_start, p.page_end) == (a.ws, a.doc, 1, 1)
    assert p.section_path == ["Part1"] and p.token_count > 0

    assert await search.ask(a) == found  # repeatable
    # Nobody's words match: semantic search alone still answers.
    assert len((await search.ask(a, "zzz")).candidates) == 3
    assert "retrieved" in caplog.text
    logged = " ".join(str(r.__dict__) for r in caplog.records)
    for secret in ("casual leave limit", "Casual leave", "₹1,00,000"):
        assert secret not in logged


# ---------------------------------------------------------------- isolation -----------


async def test_two_workspaces_with_the_same_documents_never_mix(search: Search) -> None:
    a, b = search.rig.env.a, search.rig.env.b
    for t in (a, b):
        await search.add(t, *POLICY)
    for t, other in ((a, b), (b, a)):
        found = await search.ask(t)
        assert len(found.candidates) == 3
        assert {(c.passage.workspace_id, c.passage.document_id) for c in found.candidates} == {
            (t.ws, t.doc)
        }
        # Naming the other workspace, or its document, gives what an unknown id gives.
        assert await search.ask(t, ws=other.ws) == Retrieval()
        for ids in ([other.doc], [t.doc, other.doc], [uuid.uuid4()]):
            with pytest.raises(NotFoundError):
                await search.ask(t, docs=ids)


async def test_a_member_of_both_workspaces_gets_only_the_named_one(search: Search) -> None:
    a, b = search.rig.env.a, search.rig.env.b
    for t in (a, b):
        await search.add(t, *POLICY)
    await search.rig.env.sql(
        "INSERT INTO workspace_members (workspace_id, user_id, role) VALUES (:w, :u, 'viewer')",
        w=b.ws,
        u=a.user,
    )
    for ws in (a.ws, b.ws):
        found = await search.ask(a, ws=ws)
        assert {c.passage.workspace_id for c in found.candidates} == {ws}
    with pytest.raises(NotFoundError):
        await search.ask(a, docs=[b.doc])
    # Even a vector that says "workspace A" cannot bring in B's text, which this user may read.
    chunk = next(iter(await search.rig.chunks(b)))
    await search.plant(a, chunk)
    found = await search.ask(a)
    assert found.dropped == 1
    assert {c.passage.workspace_id for c in found.candidates} == {a.ws}


async def test_equal_similarity_has_a_fixed_order(search: Search) -> None:
    """Qdrant itself returns ties in changing order."""
    a = search.rig.env.a
    vector = (await FakeEmbeddingProvider().embed_query(QUESTION)).vector
    ids = [uuid.uuid4() for _ in range(20)]
    for chunk in ids:
        await search.plant(a, chunk)
    hits = await search.rig.index.search(a.ws, [a.doc], vector, 30)
    assert [h.chunk_id for h in hits] == sorted(ids)


async def test_planted_vectors_add_nothing_and_change_no_order(search: Search) -> None:
    env = search.rig.env
    a, b = env.a, env.b
    second = replace(a, doc=await env.add_document(a))
    for t in (a, second, b):
        await search.add(t, *(f"{p} {t.doc.hex[:4]}" for p in POLICY))
    before = await search.ask(a)
    await search.plant(a, uuid.uuid4())  # no such chunk
    await search.plant(a, next(iter(await search.rig.chunks(b))))  # another workspace's
    after = await search.ask(a)
    assert after.dropped == 2 and after.candidates == before.candidates

    # A real chunk of the same workspace under the wrong document is not trusted either.
    chunk = next(c for c in before.candidates if c.passage.document_id == second.doc)
    await search.plant(a, chunk.passage.chunk_id)
    only_a = await search.ask(a, docs=[a.doc])
    assert {c.passage.document_id for c in only_a.candidates} == {a.doc} and only_a.dropped == 3


async def test_text_is_loaded_only_for_the_named_workspace(search: Search) -> None:
    """The last step alone, with a forged document list and a user who may read both."""
    env = search.rig.env
    a, b = env.a, env.b
    for t in (a, b):
        await search.add(t, *POLICY)
    await env.sql(
        "INSERT INTO workspace_members (workspace_id, user_id, role) VALUES (:w, :u, 'viewer')",
        w=b.ws,
        u=a.user,
    )
    chunks = list(await search.rig.chunks(a) | await search.rig.chunks(b))
    async with (
        create_session_factory(env.app)() as session,
        tenant_transaction(session, a.user),
    ):
        forged = [
            d
            for ws in (a.ws, b.ws)
            for d in await search_repo.searchable_documents(session, ws, search.rig.space.id)
        ]
        assert len(forged) == 2
        passages = await search_repo.load_passages(session, a.ws, forged, chunks)
    assert len(passages) == 3 and {p.workspace_id for p in passages} == {a.ws}


async def test_without_membership_there_is_nothing(search: Search) -> None:
    a = search.rig.env.a
    await search.add(a, *POLICY)
    stranger = replace(a, user=uuid.uuid4())
    assert await search.ask(stranger) == Retrieval()
    with pytest.raises(NotFoundError):
        await search.ask(stranger, docs=[a.doc])


# ---------------------------------------------------------------- current index only --


async def test_selection_and_documents_that_are_not_ready(search: Search) -> None:
    env = search.rig.env
    a = env.a
    assert await search.ask(a) == Retrieval(not_searched=[a.doc])
    await search.add(a, *POLICY)
    second = replace(a, doc=await env.add_document(a))
    await search.add(second, "Casual leave for staff")
    waiting = await env.add_document(a)
    found = await search.ask(a)
    assert set(found.searched) == {a.doc, second.doc} and found.not_searched == [waiting]
    assert {c.passage.document_id for c in found.candidates} == {a.doc, second.doc}
    chosen = await search.ask(a, docs=[second.doc, waiting])
    assert (chosen.searched, chosen.not_searched) == ([second.doc], [waiting])
    assert {c.passage.document_id for c in chosen.candidates} == {second.doc}
    assert await search.ask(a, docs=[waiting]) == Retrieval(not_searched=[waiting])


async def test_vectors_of_an_old_extraction_are_ignored(search: Search) -> None:
    a = search.rig.env.a
    await search.add(a, "Old casual leave limit")
    old = await search.rig.chunks(a)
    await search.extract(a, "New casual leave limit")
    assert await search.ask(a) == Retrieval(not_searched=[a.doc])  # not indexed yet
    await search.rig.pipeline().run_once()
    for chunk in old:
        await search.plant(a, chunk)  # as if its removal had failed
    found = await search.ask(a)
    assert found.dropped == 1 and len(found.candidates) == 1
    assert "New casual" in texts(found)[0]


async def test_a_second_chunk_profile_is_ignored(search: Search) -> None:
    """While a model is being changed, the same extraction has chunks of two profiles."""
    a = search.rig.env.a
    await search.add(a, *POLICY)
    before = await search.ask(a)
    await search.rig.env.sql(
        """INSERT INTO document_chunks (id, workspace_id, document_id, source_job_id,
             first_page_id, chunk_profile, sequence, page_start, page_end, kind, section_path,
             content, token_count, content_sha256)
           SELECT gen_random_uuid(), workspace_id, document_id, source_job_id, first_page_id,
             'other-v9', sequence, 1, 1, 'text', '{}', content || ' v9', 5, sha256(id::text::bytea)
           FROM document_chunks"""
    )
    for chunk in await search.rig.chunks(a) - {c.passage.chunk_id for c in before.candidates}:
        await search.plant(a, chunk)
    found = await search.ask(a)
    assert found.dropped == 3 and found.candidates == before.candidates


@pytest.mark.parametrize("event", ["delete", "reextract", "leave"])
async def test_a_change_during_the_search_counts(search: Search, event: str) -> None:
    env = search.rig.env
    a = env.a
    await search.add(a, *POLICY)

    async def change() -> None:
        if event == "delete":
            await search.rig.delete(a)
        elif event == "reextract":
            await search.extract(a, "New text")
        else:
            await env.sql("DELETE FROM workspace_members WHERE user_id = :u", u=a.user)

    found = await search.ask(a, embedder=Embedder(change))
    assert found.searched == [a.doc] and found.candidates == [] and found.dropped >= 3


async def test_the_same_text_in_two_documents_is_returned_once(search: Search) -> None:
    a = search.rig.env.a
    second = replace(a, doc=await search.rig.env.add_document(a))
    await search.add(a, *POLICY)
    await search.add(second, *POLICY, "Only here")
    found = await search.ask(a)
    assert len(texts(found)) == len(set(texts(found))) == 4


async def test_each_search_gives_at_most_its_share(search: Search) -> None:
    a = search.rig.env.a
    await search.add(a, *(f"casual leave rule {i}" for i in range(CANDIDATES + 10)))
    found = await search.ask(a, "casual leave")
    assert len(found.candidates) == 20
    ranks = [r for c in found.candidates for r in (c.semantic_rank, c.keyword_rank) if r]
    assert max(ranks) <= CANDIDATES


# ---------------------------------------------------------------- failures ------------


async def test_qdrant_down_or_refusing(search: Search, caplog: pytest.LogCaptureFixture) -> None:
    a = search.rig.env.a
    await search.add(a, *POLICY)
    url = str(search.rig.qdrant._client.rest_uri)  # type: ignore[attr-defined]
    for client, reason in (
        (AsyncQdrantClient(url="http://127.0.0.1:1", check_compatibility=False), "unavailable"),
        (AsyncQdrantClient(url=url, api_key="wrong", check_compatibility=False), "denied"),
    ):
        with pytest.raises(SearchUnavailableError) as e:
            await search.ask(a, client=client)
        await client.close()
        assert (e.value.status_code, e.value.code) == (503, "search_unavailable")
        assert caplog.records[-1].__dict__["reason"] == f"vector_store_{reason}"
    assert len((await search.ask(a)).candidates) == 3  # the database pool is still fine


async def test_embedder_problems(search: Search) -> None:
    a = search.rig.env.a
    await search.add(a, *POLICY)

    def failing(code: str, retryable: bool = True) -> Embedder:
        async def fail() -> None:
            raise EmbeddingError(code, retryable=retryable)

        return Embedder(fail)

    with pytest.raises(SearchUnavailableError):
        await search.ask(a, embedder=failing("embedder_unavailable"))
    with pytest.raises(QuestionError) as e:
        await search.ask(a, embedder=failing("embedding_too_long", retryable=False))
    assert e.value.code == "question_too_long"

    class Restarted(Embedder):  # configured for the right model, but the container runs another
        async def verify(self) -> None:
            raise EmbeddingError("embedder_wrong_model", retryable=False)

    class Misconfigured(Embedder):
        spec = replace(FAKE_SPEC, model_revision="2")

    for embedder in (Restarted(), Misconfigured()):
        with pytest.raises(SearchUnavailableError):
            await search.ask(a, embedder=embedder)


async def test_a_slow_keyword_search_is_not_skipped(
    search: Search, monkeypatch: pytest.MonkeyPatch
) -> None:
    a = search.rig.env.a
    await search.add(a, *POLICY)

    async def slow(session: AsyncSession, *_: Any) -> None:
        await session.execute(text("SET LOCAL statement_timeout = 50"))
        await session.execute(text("SELECT pg_sleep(5)"))

    monkeypatch.setattr(search_repo, "keyword_search", slow)
    with pytest.raises(SearchUnavailableError):
        await search.ask(a)


async def test_a_failure_or_a_lost_client_stops_the_other_search(
    search: Search, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Many times over the pool size: no connection may leak."""
    a = search.rig.env.a
    await search.add(a, *POLICY)
    real = search_repo.keyword_search
    running = asyncio.Event()

    async def slow(session: AsyncSession, *_: Any) -> None:
        running.set()
        await session.execute(text("SELECT pg_sleep(10)"))

    async def fail() -> None:
        await running.wait()
        raise EmbeddingError("embedder_busy", retryable=True)

    monkeypatch.setattr(search_repo, "keyword_search", slow)
    async with asyncio.timeout(8):
        for _ in range(12):
            with pytest.raises(SearchUnavailableError):
                await search.ask(a, embedder=Embedder(fail))
        for _ in range(12):
            running.clear()
            task = asyncio.create_task(search.ask(a))
            await running.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
    monkeypatch.setattr(search_repo, "keyword_search", real)
    assert len((await search.ask(a)).candidates) == 3


async def test_no_active_space(search: Search) -> None:
    a = search.rig.env.a
    await search.add(a, *POLICY)
    await search.rig.env.sql("UPDATE embedding_spaces SET status = 'retired'")
    assert await search.ask(a) == Retrieval(not_searched=[a.doc])
