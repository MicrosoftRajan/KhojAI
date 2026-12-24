"""Keyword search against real Postgres as the API's own role: matching, isolation, and which
index of a document counts."""

from __future__ import annotations

import os
import statistics
import time
import uuid
from dataclasses import replace

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError, InvalidRequestError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ChunkKind, DocumentChunk
from app.db.repositories import indexing as index_repo
from app.db.repositories import search as repo
from app.db.repositories.indexing import ChunkData, SourceRef
from app.db.repositories.search import KeywordHit, SearchableDocument
from app.services.rag.query import extract_terms
from tests.integration import test_indexing as ti
from tests.integration import test_processing as tp

pytestmark = pytest.mark.integration

env = ti.env
app_engine = ti.app_engine
worker_engine = ti.worker_engine
broker_engine = ti.broker_engine
indexer_engine = ti.indexer_engine
ix = ti.ix


async def index(
    ix: ti.Ix, tenant: tp.Tenant, *contents: str, profile: str = ti.PROFILE
) -> list[uuid.UUID]:
    """Finishes the waiting index job of ``tenant.doc`` with exactly these chunks."""
    job, token = await ix.must_claim(profile=profile)
    assert job.document_id == tenant.doc
    pages = await ix.leased(token, lambda s: index_repo.load_pages(s, job))
    source = [SourceRef(pages[0].elements[0].id)]
    chunks = [ChunkData(ChunkKind.TEXT, c, 5, source) for c in contents]
    ids: list[uuid.UUID] = await ix.leased(token, lambda s: index_repo.save_chunks(s, job, chunks))
    await ix.leased(token, lambda s: index_repo.complete(s, vectors=len(ids), skipped=0))
    return ids


async def add(ix: ti.Ix, tenant: tp.Tenant, *contents: str) -> list[uuid.UUID]:
    await ix.extract(tenant)
    return await index(ix, tenant, *contents)


async def searchable(
    ix: ti.Ix, tenant: tp.Tenant, ws: uuid.UUID | None = None, docs: list[uuid.UUID] | None = None
) -> list[SearchableDocument]:
    found: list[SearchableDocument] = await ix.as_app(
        tenant, lambda s: repo.searchable_documents(s, ws or tenant.ws, ix.space, docs)
    )
    return found


async def search(ix: ti.Ix, tenant: tp.Tenant, question: str, limit: int = 30) -> list[KeywordHit]:
    documents = await searchable(ix, tenant)
    hits: list[KeywordHit] = await ix.as_app(
        tenant,
        lambda s: repo.keyword_search(s, tenant.ws, documents, extract_terms(question), limit),
    )
    return hits


async def test_exact_terms_are_found_in_hindi_and_english(ix: ti.Ix) -> None:
    passages = {
        "fee": "Application fee: ₹1,00,000/- only",
        "fee_hi": "आवेदन शुल्क १,००,००० रुपये है।",
        "western": "The grant is USD 100,000.",
        "date": "Last date: 05.04.2024",
        "date_hi": "अंतिम तिथि ५/४/२०२४ है।",
        "section": "Sec. 12(3) of the Act applies.",
        "section_hi": "धारा ८० के अंतर्गत छूट।",
        "id": "Order No. GR-A/2024 dated today",
        "leave": "अर्जित अवकाश नीति। क\u094d\u200dष",
        "noise": "rows 1; 100; 00; 000; 3; 12; 80; 2024 fee order date last",
    }
    ids = dict(zip(passages, await add(ix, ix.env.a, *passages.values()), strict=True))

    async def exact(question: str) -> set[str]:
        hits = await search(ix, ix.env.a, question)
        return {name for name, i in ids.items() if i in {h.chunk_id for h in hits if h.exact}}

    for amount in ("Rs 100000", "₹1,00,000", "१,००,०००", "100,000"):
        assert await exact(f"fee {amount}") == {"fee", "fee_hi", "western"}
    for date in ("05-04-2024", "5/4/2024", "०५.०४.२०२४"):
        assert await exact(f"date {date}") == {"date", "date_hi"}
    assert await exact("What does Section 12(3) say?") == {"section"}
    assert await exact("धारा 80 क्या है") == {"section_hi"}
    assert await exact("order gr-a/2024") == {"id"}
    # Words: whole Hindi words, with or without joiners, and never part of one.
    assert [h.chunk_id for h in await search(ix, ix.env.a, "अवकाश")] == [ids["leave"]]
    assert [h.chunk_id for h in await search(ix, ix.env.a, "क\u094dष")] == [ids["leave"]]
    assert await search(ix, ix.env.a, "अवका") == []
    assert await search(ix, ix.env.a, "क्या है") == []  # only stop words


async def test_ranking_is_by_exact_terms_then_words_then_id(ix: ti.Ix) -> None:
    same = ["leave leave leave", "casual leave", "casual leave grade 1,00,000", "leave 1,00,000"]
    ids = await add(ix, ix.env.a, *same, "casual  leave", "nothing here")
    hits = await search(ix, ix.env.a, "casual leave 100000")
    assert [(h.exact, h.words) for h in hits] == [(1, 2), (1, 1), (0, 2), (0, 2), (0, 1)]
    assert [h.chunk_id for h in hits] == [ids[2], ids[3], *sorted([ids[1], ids[4]]), ids[0]]
    assert await search(ix, ix.env.a, "casual leave 100000", limit=2) == hits[:2]


@pytest.mark.parametrize("question", ["a & | !b <-> c:* '", "x'); DROP TABLE users; --", "\\"])
async def test_question_text_is_never_query_syntax(ix: ti.Ix, question: str) -> None:
    await add(ix, ix.env.a, "b c drop table")
    await search(ix, ix.env.a, question)
    # Even a phrase that did not come from extract_terms is only words.
    documents = await searchable(ix, ix.env.a)
    term = repo.Term((question,))
    await ix.as_app(ix.env.a, lambda s: repo.keyword_search(s, ix.env.a.ws, documents, [term], 5))
    assert await ix.count("users") == 2


# ---------------------------------------------------------------- isolation -----------


async def test_no_other_workspace_is_ever_searched(ix: ti.Ix) -> None:
    a, b = ix.env.a, ix.env.b
    own = await add(ix, a, "secret leave policy 1,00,000")
    foreign = await add(ix, b, "secret leave policy 1,00,000")
    terms = extract_terms("secret leave policy 1,00,000")
    assert [h.chunk_id for h in await search(ix, a, "secret policy 1,00,000")] == own
    assert [h.chunk_id for h in await search(ix, b, "secret policy 1,00,000")] == foreign

    # Asking for the other workspace or its document finds nothing to search.
    assert await searchable(ix, a, ws=b.ws) == []
    assert await searchable(ix, a, docs=[b.doc]) == []
    assert [d.document_id for d in await searchable(ix, a, docs=[a.doc, b.doc])] == [a.doc]

    # Nor does a forged list of documents, with either workspace id.
    forged = [*await searchable(ix, b), *await searchable(ix, a)]
    for ws, expected in ((a.ws, own), (b.ws, [])):
        hits = await ix.as_app(a, lambda s, ws=ws: repo.keyword_search(s, ws, forged, terms, 30))
        assert [h.chunk_id for h in hits] == expected


async def test_a_member_of_both_workspaces_searches_only_the_named_one(ix: ti.Ix) -> None:
    """Row-level security allows both here, so this is the workspace condition alone."""
    a, b = ix.env.a, ix.env.b
    own = await add(ix, a, "leave policy")
    await add(ix, b, "leave policy")
    await ix.env.sql(
        "INSERT INTO workspace_members (workspace_id, user_id, role) VALUES (:w, :u, 'viewer')",
        w=b.ws,
        u=a.user,
    )
    assert [d.document_id for d in await searchable(ix, a)] == [a.doc]
    both = [*await searchable(ix, a), *await searchable(ix, a, ws=b.ws)]
    assert len(both) == 2
    terms = extract_terms("leave policy")
    hits = await ix.as_app(a, lambda s: repo.keyword_search(s, a.ws, both, terms, 30))
    assert [h.chunk_id for h in hits] == own


async def test_without_a_tenant_context_there_is_nothing(ix: ti.Ix) -> None:
    await add(ix, ix.env.a, "leave policy")
    documents = await searchable(ix, ix.env.a)
    nobody = replace(ix.env.a, user=uuid.uuid4())
    assert await searchable(ix, nobody) == []
    terms = extract_terms("leave")
    assert (
        await ix.as_app(nobody, lambda s: repo.keyword_search(s, ix.env.a.ws, documents, terms, 30))
        == []
    )


async def test_the_search_column_is_written_only_by_postgres(ix: ti.Ix) -> None:
    await add(ix, ix.env.a, "leave policy")
    for engine_role, statement in (
        (ix.env.app, "UPDATE document_chunks SET search_vector = ''"),
        (ix.engine, "INSERT INTO document_chunks (search_vector) VALUES ('x')"),
    ):
        with pytest.raises(DBAPIError):
            async with engine_role.begin() as conn:
                await conn.execute(text(statement))

    async def load(s: AsyncSession) -> None:
        chunk = (await s.execute(select(DocumentChunk))).scalars().one()
        with pytest.raises(InvalidRequestError):  # never loaded with a chunk
            _ = chunk.search_vector

    await ix.as_app(ix.env.a, load)


# ---------------------------------------------------------------- which index counts --


async def test_only_a_finished_index_of_the_active_space_is_searched(ix: ti.Ix) -> None:
    a = ix.env.a
    assert await searchable(ix, a) == []
    await ix.extract(a)
    assert await searchable(ix, a) == []  # queued
    job, token = await ix.must_claim()
    chunks = await ix.chunks(token, job)
    await ix.leased(token, lambda s: index_repo.save_chunks(s, job, chunks))
    assert await searchable(ix, a) == []  # chunks exist, but the job is not finished
    await ix.leased(token, lambda s: index_repo.complete(s, vectors=len(chunks), skipped=0))
    assert [d.source_job_id for d in await searchable(ix, a)] == [job.source_job_id]

    space = await ix.as_app(a, repo.active_space)
    assert space.id == ix.space
    other = await ix.add_space("building")
    assert await ix.as_app(a, lambda s: repo.searchable_documents(s, a.ws, other)) == []


async def test_a_new_extraction_hides_the_document_until_it_is_indexed(ix: ti.Ix) -> None:
    a = ix.env.a
    await add(ix, a, "old policy")
    await ix.extract(a)
    assert await searchable(ix, a) == []
    new = await index(ix, a, "new policy")
    assert [h.chunk_id for h in await search(ix, a, "policy")] == new


async def test_only_the_profile_of_the_last_index_is_searched(ix: ti.Ix) -> None:
    """While a second space is built with new chunk rules, both sets of chunks exist."""
    a = ix.env.a
    building = await ix.add_space("building")
    await ix.extract(a)
    old = await index(ix, a, "leave policy")
    job, token = await ix.must_claim(building, profile="structure-v2")
    pages = await ix.leased(token, lambda s: index_repo.load_pages(s, job))
    chunk = ChunkData(ChunkKind.TEXT, "leave policy v2", 5, [SourceRef(pages[0].elements[0].id)])
    await ix.leased(token, lambda s: index_repo.save_chunks(s, job, [chunk]))
    await ix.leased(token, lambda s: index_repo.complete(s, vectors=1, skipped=0))
    assert await ix.count("document_chunks") == 2
    assert [h.chunk_id for h in await search(ix, a, "policy")] == old


async def test_a_deleted_document_is_gone_even_from_an_older_list(ix: ti.Ix) -> None:
    a = ix.env.a
    await add(ix, a, "leave policy")
    before = await searchable(ix, a)
    await ix.delete(a)
    assert await searchable(ix, a) == []
    terms = extract_terms("leave")
    assert await ix.as_app(a, lambda s: repo.keyword_search(s, a.ws, before, terms, 30)) == []


async def test_several_documents_and_a_selection(ix: ti.Ix) -> None:
    a = ix.env.a
    first = await add(ix, a, "leave policy one")
    second_doc = replace(a, doc=await ix.env.add_document(a))
    second = await add(ix, second_doc, "leave policy two")
    hits = await search(ix, a, "leave policy")
    assert {h.chunk_id for h in hits} == {*first, *second}
    chosen = await searchable(ix, a, docs=[second_doc.doc])
    assert [d.document_id for d in chosen] == [second_doc.doc]
    assert await searchable(ix, a, docs=[]) == []


# ---------------------------------------------------------------- timing --------------


@pytest.mark.skipif(not os.environ.get("PATRAMIQ_IT_TIMING"), reason="set PATRAMIQ_IT_TIMING=1")
async def test_timing_at_100_000_chunks(ix: ti.Ix, capsys: pytest.CaptureFixture[str]) -> None:
    """Prints times, asserts none: they depend on the machine. Made-up text of realistic length."""
    a = ix.env.a
    await add(ix, a, "seed")
    # 10 documents of 10,000 chunks, the maximum per document, copied from the finished one.
    documents = [replace(a, doc=await ix.env.add_document(a)) for _ in range(9)]
    for d in documents:
        await add(ix, d, "seed")
    await ix.env.sql(
        """INSERT INTO document_chunks (id, workspace_id, document_id, source_job_id,
             first_page_id, chunk_profile, sequence, page_start, page_end, kind, section_path,
             content, token_count, content_sha256)
           SELECT gen_random_uuid(), c.workspace_id, c.document_id, c.source_job_id,
             c.first_page_id, c.chunk_profile, n, 1, 1, 'text', '{}',
             (SELECT string_agg(CASE WHEN (n * 31 + w * 17) % 50 = 0 THEN 'अवकाश policy'
                 ELSE 'शब्द' || ((n * 7919 + w * 104729) % 20000) END, ' ')
                FROM generate_series(1, 150) w)
               || CASE WHEN n % 1000 = 7 THEN ' fee ₹1,00,000' ELSE '' END,
             300, sha256('x')
           FROM document_chunks c, generate_series(1, 9999) n"""
    )
    await ix.env.sql("ANALYZE document_chunks")
    total = await ix.count("document_chunks")
    lines = []
    for question in (
        "leave fee 1,00,000",
        "अवकाश policy शब्द12 शब्द99",
        " ".join(f"शब्द{i}" for i in range(32)),
    ):
        times = []
        for _ in range(6):
            started = time.perf_counter()
            hits = await search(ix, a, question)
            times.append((time.perf_counter() - started) * 1000)
        assert hits
        lines.append(
            f"{len(extract_terms(question))} terms: first {times[0]:.0f} ms, "
            f"then median {statistics.median(times[1:]):.0f} ms"
        )
    with capsys.disabled():
        print(f"\n{total} chunks\n" + "\n".join(lines))
