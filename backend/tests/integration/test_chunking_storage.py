"""Real chunker output against the real schema: everything it produces must be storable."""

from __future__ import annotations

import pytest

from app.db.models import ElementKind, PageStatus
from app.db.repositories import indexing as repo
from app.db.repositories import processing as processing_repo
from app.db.repositories.processing import ElementData, PageData
from app.services.chunking.base import CHUNK_PROFILE, elements_of
from app.services.chunking.structure import chunk_document
from tests.integration import test_indexing as ti
from tests.unit.test_chunking import COUNTER

pytestmark = pytest.mark.integration

env = ti.env
app_engine = ti.app_engine
worker_engine = ti.worker_engine
broker_engine = ti.broker_engine
indexer_engine = ti.indexer_engine
ix = ti.ix


def _page(number: int) -> PageData:
    table = {
        "caption": None,
        "columns": ["Grade", "दिन"],
        "rows": [[f"G{number}-{i}", f"{i} days " + "विवरण " * 40] for i in range(30)],
        "header_rows": 1,
    }
    return PageData(
        page_number=number,
        status=PageStatus.COMPLETED,
        elements=(
            *(
                ElementData(ElementKind.HEADING, f"स्तर {n} " + "शीर्षक " * 200, heading_level=n)
                for n in range(1, 7)
            ),
            ElementData(ElementKind.PARAGRAPH, "Chhutti ke niyam। " * 300),
            ElementData(ElementKind.TABLE, data=table),
        ),
    )


async def test_chunker_output_can_be_stored_and_repeated(ix: ti.Ix) -> None:
    await ix.env.enqueue(ix.env.a)
    extraction, token = await ix.env.must_claim()
    for number in range(1, ti.tp.PAGES + 1):
        assert await ix.env.save(token, extraction, _page(number))
    await ix.env.leased(token, lambda s: processing_repo.finish(s, "completed"))

    job, token = await ix.must_claim(profile=CHUNK_PROFILE)
    pages = await ix.leased(token, lambda s: repo.load_pages(s, job))
    result = chunk_document(elements_of(pages), len(pages), COUNTER)
    assert {c.kind.value for c in result.chunks} == {"text", "table"}
    assert max(len(c.section_path) for c in result.chunks) == 6

    first = await ix.leased(token, lambda s: repo.save_chunks(s, job, result.chunks))
    again = await ix.leased(token, lambda s: repo.save_chunks(s, job, result.chunks))
    assert first == again and len(first) == len(result.chunks) > 5
    assert await ix.count("document_chunks") == len(first)
    await ix.leased(token, lambda s: repo.complete(s, vectors=len(first), skipped=result.skipped))
    assert await ix.jobs() == [("completed", None)]
