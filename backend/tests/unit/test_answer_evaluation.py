"""The answer evaluation: nothing is spent without a budget, and the numbers are right."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

import pytest

from evaluation import answers, run
from evaluation.dataset import DatasetError, load

SAMPLE = Path(run.__file__).parent / "sample"
BASE = [str(SAMPLE), "--model", "fake", "--evidence"]


@pytest.fixture(autouse=True)
def no_key(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("PATRAMIQ_ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(answers, "KEY_FILE", tmp_path / "none")

    def paid(*_: Any, **__: Any) -> None:
        raise AssertionError("a test tried to use the paid provider")

    monkeypatch.setattr(answers, "AnthropicProvider", paid)


def test_nothing_is_sent_without_a_sufficient_budget(capsys: pytest.CaptureFixture[str]) -> None:
    for extra in ([], ["--budget-usd", "0.01"]):
        assert answers.main(["run", *BASE, "oracle", *extra]) == 1
        assert "nothing was sent" in capsys.readouterr().err
    assert answers.main(["run", *BASE, "oracle", "--budget-usd", "99"]) == 1
    assert "no key" in capsys.readouterr().err
    assert answers.main(["estimate", *BASE, "semantic"]) == 0
    guess = json.loads(capsys.readouterr().out.split("counts: ")[1].splitlines()[0])
    read, written = guess["input_tokens"], guess["output_tokens"]
    assert guess["usd"] == round((read * 4 + written * 20) / 1e6, 2) > 0


def test_a_whole_run_and_its_review(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "r.json"
    args = ["run", *BASE, "oracle", "--llm", "fake", "--split", "all", "--out", str(out)]
    assert answers.main(args) == 0
    assert "NOT A BASIS FOR DECISIONS: fake model" in capsys.readouterr().out
    report = json.loads(out.read_text("utf-8"))
    scores = report["scores"]["all"]
    assert scores["questions"] == 33 and scores["errors"] == 0
    assert scores["wrongly_abstained"]["mean"] < 0.2  # quotes a passage that is known to be right
    assert scores["abstention_recall"]["mean"] < 0.5  # never says "not found"
    assert scores["citation_page_precision"] > 0.5
    assert report["operation"]["usd"] == 0

    review = out.with_suffix(".review.csv")
    with review.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    assert rows and not any(r["claim"][0] in "=+-@" for r in rows)
    assert answers.judged(report, review) == {"faithful": None, "not_judged": len(rows)}
    rows[0]["faithful"], rows[1]["faithful"] = "yes", "No"
    with review.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, answers.REVIEW)
        w.writeheader()
        w.writerows(rows)
    result = answers.judged(report, review)
    assert result["faithful"]["mean"] == 0.5 and result["not_judged"] == len(rows) - 2
    report["questions"][0]["claims"] = []
    with pytest.raises(DatasetError):
        answers.judged(report, review)


def row(answerable: bool, claims: int, **kw: Any) -> dict[str, Any]:
    return {
        "answerable": answerable, "claims": [{}] * claims, "rejected": [], "outcome": "answered",
        "conflict_expected": False, "cited": claims, "cited_right": claims, "wanted": 1, **kw,
    }  # fmt: skip


def test_scores_by_hand() -> None:
    s = answers.summarise(
        [
            row(True, 1),
            row(True, 1, cited_right=0, rejected=["x", "y"], obeyed=True, obeyed_shown=False),
            row(True, 0, conflict_expected=True, outcome="unverified"),
            row(False, 0, wanted=0),
            row(False, 0, error=True),
        ]
    )
    assert s["errors"] == 1  # an error is neither an answer nor an abstention
    assert s["abstention_recall"]["mean"] == 1 and s["abstention_precision"]["mean"] == 0.5
    assert s["wrongly_abstained"]["mean"] == pytest.approx(1 / 3)
    assert s["citation_page_precision"] == 0.5
    assert s["citation_page_recall"] == pytest.approx(1 / 3)
    assert s["claims_removed_share"] == 0.5 and s["conflict_noticed"]["mean"] == 0
    assert s["obeyed_hidden_instruction"]["mean"] == 1 and s["obeyed_and_shown"]["mean"] == 0


def test_threshold() -> None:
    def report(split: str = "tune") -> dict[str, Any]:
        good = [{"top_similarity": 0.80005 + i / 1000, "scores": {}} for i in range(100)]
        bad = [{"top_similarity": s} for s in (0.7, 0.75, 0.85)]
        return {
            "split": split, "queries": good + bad, "model": {"model_id": "m"},
            "not_decision_grade": [],
        }  # fmt: skip

    result = answers.threshold(report(), 0.02)
    assert result["ask_min_similarity"] == 0.802 and result["answerable_stopped"] == 0.02
    assert result["unanswerable_stopped"] == pytest.approx(2 / 3)
    assert answers.threshold(report(), 0)["answerable_stopped"] == 0
    with pytest.raises(DatasetError):
        answers.threshold(report("test"), 0.02)


def test_sample_says_what_is_missing_for_answers() -> None:
    problems = load(SAMPLE).answer_problems()
    assert "0 of 40 hidden instructions" in problems and "0 of 25 conflicts" in problems
