"""The evaluation tool: metrics by hand, dataset rules, and a whole run without a model."""

from __future__ import annotations

import itertools
import json
import math
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from app.db.models import ElementKind
from app.services.chunking.base import Element
from evaluation import metrics, run
from evaluation.chunkers import fixed
from evaluation.dataset import DatasetError, element_id, load, seal

SAMPLE = Path(run.__file__).parent / "sample"


def test_metrics_by_hand() -> None:
    ranked = [{0}, set(), {0, 1}, {2}]  # evidence 0 is found twice
    assert metrics.recall(ranked, 4, 1) == 0.25 and metrics.recall(ranked, 4, 10) == 0.75
    assert metrics.precision(ranked, 2) == 0.5 and metrics.precision(ranked, 5) == 0.6
    assert metrics.reciprocal_rank([set(), {1}], 10) == 0.5
    assert metrics.reciprocal_rank([set(), {1}], 1) == metrics.reciprocal_rank([], 10) == 0
    gained = 1 + 1 / math.log2(4) + 1 / math.log2(5)
    assert metrics.ndcg(ranked, 10, ranked) == pytest.approx(gained / (2 + 1 / math.log2(3)))
    assert metrics.ndcg([{0, 1}, {2}], 10, ranked) == 1
    assert metrics.ndcg([set()], 10, [set()]) == 0
    assert metrics.auc([3, 2], [1, 2]) == 0.875 and metrics.auc([1], []) is None
    assert [metrics.percentile([4, 1, 3, 2], q) for q in (0.5, 0.95)] == [2, 4]


def test_interval_is_repeatable_and_holds_the_mean() -> None:
    values = [0.0, 1.0] * 20
    low, high = metrics.interval(values)
    assert (low, high) == metrics.interval(values) and 0.3 < low < 0.5 < high < 0.7
    assert metrics.interval([0.4, 0.4]) == (0.4, 0.4)


def test_fixed_chunks_lose_nothing_and_overlap() -> None:
    words = [f"w{i}" for i in range(100)]
    parts = [
        Element(element_id("d", f"e{n}"), 1, ElementKind.PARAGRAPH, " ".join(words[n * 50 :][:50]))
        for n in range(2)
    ]
    pieces = fixed("d", parts, run.WordCounter(), size=30, overlap=5)
    texts = [p.text.split() for p in pieces]
    assert all(len(t) <= 30 for t in texts)
    assert all(a[-5:] == b[:5] for a, b in itertools.pairwise(texts))
    assert texts[0] + [w for t in texts[1:] for w in t[5:]] == words
    assert [len(p.elements) for p in pieces] == [1, 2, 1, 1]
    huge = [Element(element_id("d", "x"), 1, ElementKind.PARAGRAPH, "a" * 900 + " b")]
    assert len(fixed("d", huge, run.WordCounter(), size=30, overlap=5)) == 2  # still ends


@pytest.fixture
def copy(tmp_path: Path) -> Path:
    return Path(shutil.copytree(SAMPLE, tmp_path / "data"))


def _change(folder: Path, name: str, line: int, change: Callable[[dict[str, Any]], Any]) -> None:
    rows = [json.loads(x) for x in (folder / name).read_text("utf-8").splitlines()]
    change(rows[line])
    (folder / name).write_text("".join(json.dumps(r) + "\n" for r in rows), "utf-8")


@pytest.mark.parametrize(
    ("name", "change", "message"),
    [
        ("queries.jsonl", lambda q: q["evidence"][0].update(quote="invented"), "quote is not in"),
        ("queries.jsonl", lambda q: q["evidence"][0].update(element="e99"), "unknown element"),
        ("queries.jsonl", lambda q: q.update(evidence=[]), "no_answer"),
        ("queries.jsonl", lambda q: q.update(id="q002"), "appears twice"),
        ("queries.jsonl", lambda q: q.update(note="x"), "queries.jsonl:1"),
        ("documents.jsonl", lambda d: d.pop("licence"), "documents.jsonl:1"),
        ("documents.jsonl", lambda d: d["pages"][0]["elements"][1].update(id="e1"), "twice"),
        ("documents.jsonl", lambda d: d["pages"][0]["elements"][1].update(data={}), "carry data"),
    ],
)
def test_wrong_data_is_refused(copy: Path, name: str, change: Any, message: str) -> None:
    _change(copy, name, 0, change)
    with pytest.raises(DatasetError, match="differs from the manifest"):
        load(copy)
    seal(copy)
    with pytest.raises(DatasetError, match=message):
        load(copy)


def test_sample_is_valid_but_never_a_basis_for_decisions() -> None:
    problems = load(SAMPLE).problems()
    assert problems[0] == "not reviewed by people" and "6 of 60 documents" in problems


def test_evidence_needs_the_quoted_words(copy: Path) -> None:
    data = load(copy)
    query = next(q for q in data.queries if q.evidence)
    pieces, failed = run.make_pieces(data, "structure", run.WordCounter())
    assert failed == []
    element = element_id(query.evidence[0].document, query.evidence[0].element)
    piece = next(p for p in pieces if element in p.elements)
    assert run.evidence_in(query, piece, piece.text) == {0}
    assert run.evidence_in(query, piece, "other half of a split paragraph") == set()
    other = next(p for p in pieces if element not in p.elements)
    assert run.evidence_in(query, other, piece.text) == set()


def test_whole_run_and_comparison(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    files = []
    for chunker in ("fixed", "structure"):
        files.append(str(tmp_path / f"{chunker}.json"))
        args = ["measure", str(SAMPLE), "--model", "fake", "--split", "all"]
        assert run.main([*args, "--chunker", chunker, "--out", files[-1]]) == 0
    assert "NOT A BASIS FOR DECISIONS: fake model" in capsys.readouterr().out
    report = json.loads(Path(files[1]).read_text("utf-8"))
    assert report["scores"]["all"]["questions"] == 27 and len(report["queries"]) == 33
    assert report["lost_by_chunking"] == 0 and report["failed_documents"] == []
    assert all(0 <= report["scores"]["all"][s]["mean"] <= 1 for s in run.SCORES)

    assert run.main(["compare", files[0], files[0]]) == 0
    same = json.loads(capsys.readouterr().out.split("NOT A BASIS")[0])
    assert same["ndcg@10_change"]["all"]["mean"] == 0 and same["better_overall"] is False
    assert "not the held-out split" in same["not_decision_grade"]

    tune = str(tmp_path / "tune.json")
    assert run.main(["measure", str(SAMPLE), "--model", "fake", "--out", tune]) == 0
    assert run.main(["compare", files[1], tune]) == 1  # different questions
    assert "different data" in capsys.readouterr().err


def test_missing_model_files_are_explained(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    args = ["measure", str(SAMPLE), "--model", "me5-small", "--models", str(tmp_path)]
    assert run.main(args) == 1
    assert "fetch_model.py --model me5-small" in capsys.readouterr().err
