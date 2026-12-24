"""Merging two result lists, without a database."""

from __future__ import annotations

import hashlib
import random
import uuid

import pytest

from app.db.repositories.search import KeywordHit, Passage
from app.services.rag.retrieval import KEEP, RRF_K, fuse, merge
from app.services.vectorstore.chunk_index import Hit

WS, DOC, OTHER = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
IDS = [uuid.UUID(int=n) for n in range(100)]


def passage(n: int, text: str | None = None, document: uuid.UUID = DOC) -> Passage:
    content = text or f"text {n}"
    digest = hashlib.sha256(content.encode()).digest()
    return Passage(IDS[n], WS, document, uuid.uuid4(), n, 1, 1, "text", [], content, 3, digest)


def semantic(*numbers: int, document: uuid.UUID = DOC) -> list[Hit]:
    return [Hit(IDS[n], document, 0.9) for n in numbers]


def keyword(*numbers: int, document: uuid.UUID = DOC) -> list[KeywordHit]:
    return [KeywordHit(IDS[n], document, 0, 1) for n in numbers]


def test_fusion_adds_reciprocal_ranks() -> None:
    fused = fuse(IDS[:3], [IDS[2], IDS[9]])
    assert [i.int for i, _ in fused] == [2, 0, 1, 9]
    assert fused[0][1] == pytest.approx(1 / (RRF_K + 3) + 1 / (RRF_K + 1))
    assert fused[1][1] == pytest.approx(1 / (RRF_K + 1))
    assert fuse([], []) == []


def test_ties_are_broken_by_id_whichever_list_comes_first() -> None:
    assert [i.int for i, _ in fuse([IDS[7], IDS[4]], [IDS[4], IDS[7]])] == [4, 7]
    assert fuse([IDS[7]], [IDS[4]]) == fuse([IDS[4]], [IDS[7]])


def test_a_chunk_found_twice_is_one_candidate_with_both_ranks() -> None:
    found, dropped = merge(semantic(1, 2), keyword(2, 3), [passage(n) for n in (1, 2, 3)])
    assert [(c.passage.chunk_id.int, c.semantic_rank, c.keyword_rank) for c in found] == [
        (2, 2, 1),
        (1, 1, None),
        (3, None, 2),
    ]
    assert dropped == 0


def test_hits_without_a_usable_passage_do_not_even_take_a_rank() -> None:
    # 5 is unknown; 6 is known, but the vector claims another document.
    hits = [*semantic(5), *semantic(6, document=OTHER), *semantic(1)]
    found, dropped = merge(hits, keyword(6), [passage(1), passage(6)])
    assert dropped == 2
    assert [(c.passage.chunk_id.int, c.semantic_rank, c.keyword_rank) for c in found] == [
        (1, 1, None),
        (6, None, 1),
    ]


def test_the_same_text_is_returned_once_and_does_not_use_up_places() -> None:
    copies = [passage(n, "same", document=OTHER if n % 2 else DOC) for n in range(10)]
    others = [passage(n) for n in range(10, 40)]
    hits = [Hit(p.chunk_id, p.document_id, 0.9) for p in [*copies, *others]]
    found, _ = merge(hits, [], [*copies, *others])
    assert [c.passage.chunk_id.int for c in found] == [0, *range(10, 10 + KEEP - 1)]


def test_random_lists_give_repeatable_unique_and_sorted_results() -> None:
    rng = random.Random(6)  # noqa: S311
    for _ in range(200):
        a, b = (rng.sample(range(60), rng.randint(0, 30)) for _ in range(2))
        passages = [passage(n) for n in rng.sample(range(60), 40)]
        found, dropped = merge(semantic(*a), keyword(*b), passages)
        rng.shuffle(passages)
        assert merge(semantic(*a), keyword(*b), passages) == (found, dropped)
        ids = [c.passage.chunk_id for c in found]
        assert len(ids) == len(set(ids)) <= KEEP
        assert set(ids) <= {p.chunk_id for p in passages}
        assert [c.score for c in found] == sorted((c.score for c in found), reverse=True)
