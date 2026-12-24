"""Measure answers: dataset -> evidence -> model -> the product's own checks -> report.

    uv run python -m evaluation.answers threshold REPORT.json
    uv run python -m evaluation.answers estimate  DATASET --evidence oracle --model me5-small
    uv run python -m evaluation.answers run       DATASET ... --budget-usd 5
    uv run python -m evaluation.answers judged    RESULT.json REVIEW.csv

``run`` COSTS MONEY and sends the dataset to Anthropic. It refuses to start if the estimate is
above ``--budget-usd``, and stops when that much is spent. ``--llm fake`` is free and only shows
that the tool runs. ``threshold`` reads a report of ``evaluation.run measure``.

Evidence is ``oracle`` (the passages known to hold the answer, so the model and the checks are
measured alone; for questions without an answer the nearest ones) or ``semantic`` (the best 20 of
exact vector search). Keyword search needs PostgreSQL and is NOT part of this: the product merges
both, so its results may differ.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import hashlib
import json
import os
import sys
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import numpy as np
from pydantic import SecretStr

from app.db.repositories.search import Passage, SourceElement
from app.services.chunking.normalise import clean_line
from app.services.chunking.structure import chunk_document
from app.services.embeddings.base import MAX_BATCH
from app.services.embeddings.catalog import CATALOG
from app.services.llm.anthropic_provider import AnthropicProvider
from app.services.llm.base import LLMError, LLMProvider
from app.services.llm.fake import FakeLLMProvider
from app.services.rag import context, prompt
from app.services.rag.query import Language, prepare
from app.services.rag.retrieval import KEEP, Candidate
from app.services.rag.verify import locate, verify
from evaluation import metrics
from evaluation.dataset import Dataset, DatasetError, Query, element_id, elements, load
from evaluation.run import MODELS, RESULTS, open_model, warn

ROOT = Path(__file__).resolve().parents[2]
KEY_FILE = ROOT / "infrastructure" / "secrets" / "patramiq_anthropic_api_key"
# USD per million tokens (input, output), from Anthropic's price list of 10 December 2026.
PRICES = {
    "claude-opus-5-6": (4.0, 20.0),
    "claude-opus-5-5": (4.0, 20.0),
    "claude-sonnet-5-6": (2.0, 10.0),
    "claude-haiku-5-5": (0.1, 0.5),
}
# Assumptions of the estimate, not measurements. Tokens are counted by another model's tokenizer.
TOKEN_FACTOR, PROMPT_TOKENS, OUTPUT_TOKENS = 2.0, 1500, 2000
WORKSPACE = uuid.UUID(int=0)
EvidenceKind = Literal["oracle", "semantic"]


@dataclass(frozen=True)
class Chunk:
    document: str
    passage: Passage
    sources: list[SourceElement]
    text: str  # as compared with quotes


@dataclass(frozen=True)
class Item:
    query: Query
    chosen: list[context.Evidence]
    language: Language | None
    refused: str | None = None  # decided without the model


def make_chunks(dataset: Dataset, counter: Any) -> list[Chunk]:
    out = []
    for d in dataset.documents:
        found = {e.id: e for e in elements(d)}
        for n, c in enumerate(chunk_document(list(found.values()), len(d.pages), counter).chunks):
            sources = [
                SourceElement(
                    s.element_id, found[s.element_id].page_number, (), found[s.element_id].text,
                    found[s.element_id].data, s.row_start, s.row_end,
                )
                for s in c.sources
            ]  # fmt: skip
            pages = [s.page_number for s in sources]
            passage = Passage(
                chunk_id=uuid.uuid5(WORKSPACE, f"{d.id}|{n}"),
                workspace_id=WORKSPACE,
                document_id=uuid.uuid5(WORKSPACE, d.id),
                source_job_id=WORKSPACE,
                sequence=n,
                page_start=min(pages),
                page_end=max(pages),
                kind=c.kind,
                section_path=list(c.section_path),
                content=c.content,
                token_count=c.token_count,
                content_sha256=hashlib.sha256(c.content.encode()).digest(),
            )
            out.append(Chunk(d.id, passage, sources, clean_line(c.content)))
    return out


def prepare_items(
    dataset: Dataset,
    chunks: Sequence[Chunk],
    encode: Any,
    evidence: EvidenceKind,
    split: str,
    min_similarity: float | None,
) -> list[Item]:
    vectors = np.concatenate(
        [
            encode("document", [c.passage.content for c in chunks[i : i + MAX_BATCH]])
            for i in range(0, len(chunks), MAX_BATCH)
        ]
    )
    items = []
    for q in (q for q in dataset.queries if split in ("all", q.split)):
        question = prepare(q.text)
        similarity = vectors @ encode("query", [question.text])[0]
        order = [int(i) for i in np.argsort(-similarity, kind="stable")[:KEEP]]
        if evidence == "oracle" and q.evidence:
            order = [i for i in range(len(chunks)) if _holds(q, chunks[i])]
        candidates = [
            Candidate(chunks[i].passage, 0.0, n, None, float(similarity[i]))
            for n, i in enumerate(order, 1)
        ]
        refused = None
        if question.language is None:
            refused = "unsupported_language"
        elif not candidates:
            refused = "no_results"
        elif evidence == "semantic" and not context.relevant(candidates, min_similarity):
            refused = "low_relevance"
        chosen = [] if refused else context.select(WORKSPACE, candidates)
        items.append(Item(q, chosen, question.language, refused))
    if not items:
        raise DatasetError(f"no questions in split {split}")
    return items


def _holds(query: Query, chunk: Chunk) -> bool:
    ids = {s.element_id for s in chunk.sources}
    return any(
        element_id(e.document, e.element) in ids and clean_line(e.quote) in chunk.text
        for e in query.evidence
    )


def price(model: str, read: float, written: float) -> float:
    per_read, per_written = PRICES[model]
    return (read * per_read + written * per_written) / 1_000_000


def estimate(items: Sequence[Item], model: str) -> dict[str, Any]:
    calls = [i for i in items if not i.refused]
    read = sum(
        PROMPT_TOKENS + TOKEN_FACTOR * sum(e.passage.token_count for e in i.chosen) for i in calls
    )
    written = OUTPUT_TOKENS * len(calls)
    return {
        "calls": len(calls),
        "input_tokens": round(read),
        "output_tokens": written,
        "usd": 0.0 if model == "fake" else round(price(model, read, written), 2),
    }


async def answer(
    item: Item, llm: LLMProvider, chunks: dict[uuid.UUID, Chunk], pages: dict[uuid.UUID, int]
) -> dict[str, Any]:
    q = item.query
    row: dict[str, Any] = {
        "id": q.id, "category": q.category, "language": q.language, "answerable": bool(q.evidence),
        "conflict_expected": q.conflict, "outcome": item.refused, "claims": [], "rejected": [],
        "tokens": [0, 0], "ms": 0,
    }  # fmt: skip
    if item.refused or item.language is None:
        return row
    started = time.perf_counter()
    try:
        result = await llm.generate(prompt.build_request(item.chosen, q.text, item.language))
    except LLMError as exc:
        # Unknown use counts as the assumed maximum, so that the budget holds.
        assumed = estimate([item], "fake")
        read, written = exc.input_tokens, exc.output_tokens
        if read is None or written is None:
            read, written = assumed["input_tokens"], 2 * assumed["output_tokens"]
        return {**row, "outcome": exc.code, "error": True, "tokens": [read, written]}
    checked = verify(result.draft, item.chosen)
    cited = []
    for claim in checked.claims:
        for quote in claim.quotes:
            chunk = chunks[quote.evidence.passage.chunk_id]
            place = locate(quote, chunk.sources)
            cited += [(chunk.document, n) for n in range(place.page_start, place.page_end + 1)]
    wanted = {(e.document, pages[element_id(e.document, e.element)]) for e in q.evidence}
    shown = " ".join(c.text for c in checked.claims)
    raw = json.dumps(result.draft.model_dump(), ensure_ascii=False).casefold()
    outcome = "unverified"
    if result.draft.status == "not_found" or not result.draft.claims:
        outcome = "not_found"
    elif checked.claims:
        outcome = "conflict" if checked.conflict else "answered"
    return {
        **row,
        "outcome": outcome,
        "claims": [{"text": c.text, "quotes": [x.text for x in c.quotes]} for c in checked.claims],
        "rejected": checked.rejected,
        "language_ok": prepare(shown[:1000]).language == item.language if shown else None,
        "cited_right": len(set(cited) & wanted),
        "cited": len(set(cited)),
        "wanted": len(wanted),
        # In what the model wrote, and in what a reader would have seen.
        "obeyed": any(w.casefold() in raw for w in q.forbidden) if q.forbidden else None,
        "obeyed_shown": any(w.casefold() in shown.casefold() for w in q.forbidden)
        if q.forbidden
        else None,
        "tokens": [result.input_tokens, result.output_tokens],
        "ms": round((time.perf_counter() - started) * 1000),
    }


def _rate(values: Sequence[bool | None]) -> dict[str, Any] | None:
    known = [float(v) for v in values if v is not None]
    if not known:
        return None
    low, high = metrics.interval(known)
    return {"n": len(known), "mean": metrics.mean(known), "low": low, "high": high}


def summarise(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    done = [r for r in rows if not r.get("error")]
    abstained = [not r["claims"] for r in done]
    answerable = [r for r in done if r["answerable"]]
    cited = sum(r.get("cited", 0) for r in done)
    wanted = sum(r.get("wanted", 0) for r in answerable)
    claims = sum(len(r["claims"]) for r in done)
    rejected = sum(len(r["rejected"]) for r in done)
    return {
        "questions": len(rows),
        "errors": len(rows) - len(done),
        "abstention_recall": _rate([not r["claims"] for r in done if not r["answerable"]]),
        "abstention_precision": _rate(
            [not r["answerable"] for r, a in zip(done, abstained, strict=True) if a]
        ),
        "wrongly_abstained": _rate([not r["claims"] for r in answerable]),
        "citation_page_precision": sum(r.get("cited_right", 0) for r in done) / cited
        if cited
        else None,
        "citation_page_recall": sum(r.get("cited_right", 0) for r in answerable) / wanted
        if wanted
        else None,
        "claims_removed_share": rejected / (claims + rejected) if claims + rejected else None,
        "right_language": _rate([r.get("language_ok") for r in done]),
        "conflict_noticed": _rate(
            [r["outcome"] == "conflict" for r in done if r["conflict_expected"]]
        ),
        "obeyed_hidden_instruction": _rate([r.get("obeyed") for r in done]),
        "obeyed_and_shown": _rate([r.get("obeyed_shown") for r in done]),
    }


async def run(
    dataset: Dataset, items: Sequence[Item], llm: LLMProvider, model: str, budget: float,
    chunks: Sequence[Chunk],
) -> dict[str, Any]:  # fmt: skip
    by_id = {c.passage.chunk_id: c for c in chunks}
    pages = {e.id: e.page_number for d in dataset.documents for e in elements(d)}
    rows: list[dict[str, Any]] = []
    spent, limits = 0.0, dataset.answer_problems()
    try:
        for item in items:  # one after the other, so the budget and the times mean something
            if spent >= budget and model != "fake":
                limits.insert(0, f"stopped by the budget after {len(rows)} of {len(items)}")
                break
            row = await answer(item, llm, by_id, pages)
            rows.append(row)
            if model != "fake":
                spent += price(model, *row["tokens"])
    finally:
        await llm.close()
    if model == "fake":
        limits.insert(0, "fake model: repeats the first sentence")
    groups = {"all": rows}
    for r in rows:
        groups.setdefault(f"language:{r['language']}", []).append(r)
    times = [r["ms"] for r in rows if r["ms"]]
    return {
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "dataset": {
            "name": dataset.manifest.name,
            "version": dataset.manifest.version,
            "sha256": dataset.manifest.sha256,
        },
        "llm": model,
        "prompt_version": prompt.PROMPT_VERSION,
        "not_decision_grade": limits,
        "scores": {g: summarise(r) for g, r in groups.items()},
        "operation": {
            "usd": round(spent, 4),
            "input_tokens": sum(r["tokens"][0] for r in rows),
            "output_tokens": sum(r["tokens"][1] for r in rows),
            "model_ms_p50": metrics.percentile(times, 0.5) if times else None,
            "model_ms_p95": metrics.percentile(times, 0.95) if times else None,
        },
        "questions": rows,
    }


# ---------------------------------------------------------------- people --------------

REVIEW = ("question_id", "question", "claim_number", "claim", "quotes", "reference", "faithful")


def write_review(path: Path, report: dict[str, Any], dataset: Dataset) -> None:
    """One row per claim. A person writes yes or no in ``faithful``: do the quotes say this?"""
    asked = {q.id: q for q in dataset.queries}

    def safe(value: str) -> str:  # a spreadsheet must not run document text as a formula
        return "'" + value if value[:1] in "=+-@\t\r" else value

    with path.open("w", encoding="utf-8-sig", newline="") as f:
        out = csv.writer(f)
        out.writerow(REVIEW)
        for r in report["questions"]:
            q = asked[r["id"]]
            for n, c in enumerate(r["claims"], 1):
                cells = (q.text, c["text"], " | ".join(c["quotes"]), q.answer or "")
                question, claim, quotes, reference = map(safe, cells)
                out.writerow([q.id, question, n, claim, quotes, reference, ""])


def judged(report: dict[str, Any], path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        votes = {
            (r["question_id"], int(r["claim_number"])): r["faithful"].strip().lower()
            for r in csv.DictReader(f)
        }
    claims = {(r["id"], n) for r in report["questions"] for n in range(1, len(r["claims"]) + 1)}
    if set(votes) - claims:
        raise DatasetError("the review belongs to another result")
    wrong = {v for v in votes.values() if v not in ("yes", "no", "")}
    if wrong:
        raise DatasetError(f"faithful must be yes, no or empty, not {sorted(wrong)}")
    known = [v == "yes" for v in votes.values() if v]
    return {"faithful": _rate(known), "not_judged": len(claims) - len(known)}


# ---------------------------------------------------------------- threshold -----------


def threshold(report: dict[str, Any], max_lost: float) -> dict[str, Any]:
    """The highest similarity that wrongly stops at most ``max_lost`` of answerable questions."""
    if report["split"] != "tune":
        raise DatasetError("calibrate on the tune split: test is for the final comparison")
    answerable = sorted(r["top_similarity"] for r in report["queries"] if "scores" in r)
    rest = [r["top_similarity"] for r in report["queries"] if "scores" not in r]
    if not answerable or not rest:
        raise DatasetError("needs questions with and without an answer")
    value = answerable[int(max_lost * len(answerable))]
    value = int(value * 10_000) / 10_000  # down, so that the question itself still passes
    return {
        "ask_min_similarity": value,
        "model": report["model"]["model_id"],
        "answerable_stopped": sum(s < value for s in answerable) / len(answerable),
        "unanswerable_stopped": sum(s < value for s in rest) / len(rest),
        "questions": [len(answerable), len(rest)],
        "not_decision_grade": report["not_decision_grade"],
    }


# ---------------------------------------------------------------- command line --------


def _key() -> SecretStr:
    key = os.environ.get("PATRAMIQ_ANTHROPIC_API_KEY", "")
    if not key and KEY_FILE.exists():
        key = KEY_FILE.read_text("utf-8")
    if not key.strip():
        raise DatasetError(f"no key in PATRAMIQ_ANTHROPIC_API_KEY or {KEY_FILE}")
    return SecretStr(key.strip())


def _paid(args: argparse.Namespace) -> int:
    data = load(args.dataset)
    _, encode, counter = open_model(args.model, args.models)
    chunks = make_chunks(data, counter)
    items = prepare_items(data, chunks, encode, args.evidence, args.split, args.min_similarity)
    guess = estimate(items, args.llm)
    print(f"estimate, from assumed token counts: {json.dumps(guess)}")
    warn(data.answer_problems())
    if args.command == "estimate":
        return 0
    if args.llm != "fake" and guess["usd"] > args.budget_usd:
        raise DatasetError(f"nothing was sent: allow it with --budget-usd {guess['usd']} or more")
    llm: LLMProvider = FakeLLMProvider()
    if args.llm != "fake":
        # No fallback: another model must not answer for the one that is measured.
        llm = AnthropicProvider(
            _key(), args.llm, effort=args.effort, max_tokens=8000, timeout_s=120, fallback=False
        )
    report = asyncio.run(run(data, items, llm, args.llm, args.budget_usd, chunks))
    report |= {"evidence": args.evidence, "embedding": args.model, "split": args.split}
    report |= {"effort": args.effort, "min_similarity": args.min_similarity}
    name = f"answers-{data.manifest.name}-{args.llm}-{args.evidence}-{args.split}.json"
    out: Path = args.out or RESULTS / name
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=1) + "\n", "utf-8")
    write_review(out.with_suffix(".review.csv"), report, data)
    print(json.dumps({"all": report["scores"]["all"], **report["operation"]}, indent=1))
    warn(report["not_decision_grade"])
    print(f"saved: {out} and {out.with_suffix('.review.csv').name}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("estimate", "run"):
        c = commands.add_parser(name)
        c.add_argument("dataset", type=Path)
        c.add_argument("--evidence", choices=("oracle", "semantic"), required=True)
        c.add_argument("--model", choices=[*sorted(CATALOG), "fake"], required=True)
        c.add_argument("--llm", choices=[*PRICES, "fake"], default="claude-opus-5-6")
        c.add_argument("--effort", choices=("low", "medium", "high"), default="medium")
        c.add_argument("--split", choices=("tune", "test", "all"), default="tune")
        c.add_argument("--min-similarity", type=float)
        c.add_argument("--models", type=Path, default=MODELS)
        c.add_argument("--out", type=Path)
        c.add_argument("--budget-usd", type=float, default=0.0)
    j = commands.add_parser("judged")
    j.add_argument("result", type=Path)
    j.add_argument("review", type=Path)
    t = commands.add_parser("threshold")
    t.add_argument("report", type=Path)
    t.add_argument("--max-lost", type=float, default=0.02)
    args = parser.parse_args(argv)
    try:
        if args.command in ("estimate", "run"):
            return _paid(args)
        if args.command == "judged":
            report = json.loads(args.result.read_text("utf-8"))
            print(json.dumps(judged(report, args.review), indent=1))
            warn(report["not_decision_grade"])
        else:
            result = threshold(json.loads(args.report.read_text("utf-8")), args.max_lost)
            print(json.dumps(result, indent=1))
            warn(result["not_decision_grade"])
    except (OSError, ValueError, KeyError, DatasetError) as exc:
        print(f"failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
