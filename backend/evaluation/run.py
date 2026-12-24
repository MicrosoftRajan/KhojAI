"""Measure retrieval quality: dataset -> chunks -> vectors -> exact search -> report.

    uv run python -m evaluation.run check   DATASET
    uv run python -m evaluation.run measure DATASET --model me5-small [--chunker fixed]
    uv run python -m evaluation.run compare BASELINE.json CANDIDATE.json

Uses the embedder's own code on local model files (scripts/fetch_model.py); nothing is
downloaded or sent anywhere. Search is exact, so an index cannot hide a weak model.
``--model fake`` only shows that the tool runs: its numbers say nothing about quality.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import platform
import resource
import sys
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np

from app.services.chunking.base import ChunkingError
from app.services.chunking.normalise import clean_line
from app.services.chunking.tokens import CHUNK_TOKENIZER, FileTokenCounter, TokenCounter
from app.services.embeddings.base import MAX_BATCH
from app.services.embeddings.catalog import CATALOG, EmbeddingSpec
from app.services.embeddings.fake import FakeEmbeddingProvider
from evaluation import metrics
from evaluation.chunkers import CHUNKERS, Piece, fixed, profile, structure
from evaluation.dataset import (
    Dataset,
    DatasetError,
    Query,
    element_id,
    elements,
    load,
    seal,
)

ROOT = Path(__file__).resolve().parents[1]
MODELS = ROOT / ".cache" / "models"
RESULTS = Path(__file__).parent / "results"
SCORES = ("recall@5", "recall@10", "precision@5", "mrr@10", "ndcg@10")
Encode = Callable[[str, list[str]], np.ndarray[Any, Any]]  # ("query"|"document", texts)


class WordCounter:
    """Stands in for the pinned tokenizer, together with ``--model fake`` only."""

    def count(self, text: str) -> int:
        return len(text.split())


def open_model(name: str, models: Path) -> tuple[EmbeddingSpec, Encode, TokenCounter]:
    if name == "fake":
        fake = FakeEmbeddingProvider()
        return (
            fake.spec,
            lambda _, texts: np.array([fake._one(t).vector for t in texts], dtype=np.float32),
            WordCounter(),
        )
    from app.services.embeddings import embedder_server  # needs the embedder's packages

    entry = CATALOG[name]
    spec = entry.spec
    folder = models / spec.model_id.replace("/", "--") / spec.model_revision
    tokenizer = models / CHUNK_TOKENIZER.model_id.replace("/", "--") / CHUNK_TOKENIZER.revision
    try:
        counter = FileTokenCounter(tokenizer / CHUNK_TOKENIZER.name)
        model = embedder_server.Model(entry, folder, threads=2)  # checks the pinned hashes
    except FileNotFoundError:
        raise DatasetError(f"run scripts/fetch_model.py --model {name} first") from None

    def encode(kind: str, texts: list[str]) -> np.ndarray[Any, Any]:
        _, raw = model.embed(kind, texts)
        return np.frombuffer(raw, dtype="<f4").reshape(len(texts), spec.dimension)

    return spec, encode, counter


def make_pieces(
    dataset: Dataset, chunker: str, counter: TokenCounter
) -> tuple[list[Piece], list[str]]:
    pieces: list[Piece] = []
    failed: list[str] = []
    for d in dataset.documents:
        try:
            if chunker == "structure":
                pieces += structure(d.id, elements(d), len(d.pages), counter)
            else:
                pieces += fixed(d.id, elements(d), counter)
        except ChunkingError as exc:
            failed.append(f"{d.id}: {exc.code}")
    return pieces, failed


def evidence_in(query: Query, piece: Piece, text: str) -> frozenset[int]:
    """Numbers of the query's evidence in this piece: same element AND the quoted words, so half
    of a split table does not count for a row in the other half."""
    return frozenset(
        i
        for i, ev in enumerate(query.evidence)
        if piece.document == ev.document
        and element_id(ev.document, ev.element) in piece.elements
        and clean_line(ev.quote) in text
    )


def measure(
    dataset: Dataset, model: str, chunker: str, split: str, models: Path = MODELS
) -> dict[str, Any]:
    queries = [q for q in dataset.queries if split in ("all", q.split)]
    if not queries:
        raise DatasetError(f"no questions in split {split}")
    spec, encode, counter = open_model(model, models)
    started = time.perf_counter()
    pieces, failed = make_pieces(dataset, chunker, counter)
    if not pieces:
        raise DatasetError("no document could be chunked")
    chunk_s = time.perf_counter() - started
    order = sorted(range(len(pieces)), key=lambda i: len(pieces[i].text))
    vectors = np.empty((len(pieces), spec.dimension), dtype=np.float32)
    started = time.perf_counter()
    for i in range(0, len(order), MAX_BATCH):
        batch = order[i : i + MAX_BATCH]
        vectors[batch] = encode("document", [pieces[j].text for j in batch])
    embed_s = time.perf_counter() - started

    texts = [clean_line(p.text) for p in pieces]
    encode("query", [queries[0].text])  # warm up, not timed
    rows, latency = [], []
    for q in queries:
        started = time.perf_counter()
        similarity = vectors @ encode("query", [q.text])[0]
        top = np.argsort(-similarity, kind="stable")[:10]
        latency.append((time.perf_counter() - started) * 1000)
        row: dict[str, Any] = {
            "id": q.id,
            "category": q.category,
            "language": q.language,
            "top_similarity": round(float(similarity[top[0]]), 6),
        }
        if q.evidence:
            every = [evidence_in(q, p, t) for p, t in zip(pieces, texts, strict=True)]
            ranked = [every[i] for i in top]
            n = len(q.evidence)
            row["scores"] = {
                "recall@5": metrics.recall(ranked, n, 5),
                "recall@10": metrics.recall(ranked, n, 10),
                "precision@5": metrics.precision(ranked, 5),
                "mrr@10": metrics.reciprocal_rank(ranked, 10),
                "ndcg@10": metrics.ndcg(ranked, 10, every),
            }
            # No model can find these: the chunker cut through them or dropped them.
            row["lost_by_chunking"] = n - len(set().union(*every))
        rows.append(row)

    answerable = [r for r in rows if "scores" in r]
    groups = {"all": answerable}
    for r in answerable:
        for name in (f"category:{r['category']}", f"language:{r['language']}"):
            groups.setdefault(name, []).append(r)
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    limits = dataset.problems()
    if len(pieces) < 100:
        limits.insert(0, f"only {len(pieces)} chunks: ten results cover much of the corpus")
    if model == "fake":
        limits.insert(0, "fake model: word overlap, not a language model")
    return {
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "dataset": {
            "name": dataset.manifest.name,
            "version": dataset.manifest.version,
            "sha256": dataset.manifest.sha256,
        },
        "split": split,
        "model": dataclasses.asdict(spec),
        "chunk_profile": profile(chunker),
        "not_decision_grade": limits,
        "scores": {g: summary(r) for g, r in groups.items()},
        "no_answer_auc": metrics.auc(
            [r["top_similarity"] for r in answerable],
            [r["top_similarity"] for r in rows if "scores" not in r],
        ),
        "lost_by_chunking": sum(r["lost_by_chunking"] for r in answerable),
        "failed_documents": failed,
        "operation": {
            "machine": f"{platform.system()} {platform.machine()}",
            "documents": len(dataset.documents),
            "chunks": len(pieces),
            "chunking_s": round(chunk_s, 3),
            "embedding_s": round(embed_s, 3),
            "chunks_per_s": round(len(pieces) / embed_s, 1),
            "query_ms_p50": round(metrics.percentile(latency, 0.5), 2),
            "query_ms_p95": round(metrics.percentile(latency, 0.95), 2),
            "peak_memory_mb": round(peak / (1 << 20 if sys.platform == "darwin" else 1 << 10)),
        },
        "queries": rows,
    }


def summary(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {"questions": len(rows)}
    for name in SCORES if rows else ():
        values = [r["scores"][name] for r in rows]
        low, high = metrics.interval(values)
        out[name] = {"mean": metrics.mean(values), "low": low, "high": high}
    return out


def compare(baseline: dict[str, Any], candidate: dict[str, Any]) -> dict[str, Any]:
    """Per question, so that easy and hard questions cancel out. Same questions only."""
    if (baseline["dataset"], baseline["split"]) != (candidate["dataset"], candidate["split"]):
        raise DatasetError("results are from different data or splits")
    before = {r["id"]: r for r in baseline["queries"] if "scores" in r}
    after = {r["id"]: r for r in candidate["queries"] if "scores" in r}
    groups: dict[str, list[float]] = {}
    for key, row in before.items():
        change = after[key]["scores"]["ndcg@10"] - row["scores"]["ndcg@10"]
        for g in ("all", f"language:{row['language']}"):
            groups.setdefault(g, []).append(change)
    out = {}
    for g, changes in groups.items():
        low, high = metrics.interval(changes)
        out[g] = {
            "questions": len(changes),
            "mean": metrics.mean(changes),
            "low": low,
            "high": high,
        }
    limits = [*baseline["not_decision_grade"], *candidate["not_decision_grade"]]
    if baseline["split"] != "test":
        limits.append("not the held-out split")
    return {
        "ndcg@10_change": out,
        "better_overall": out["all"]["low"] > 0,
        "worse_languages": sorted(g for g, c in out.items() if g != "all" and c["high"] < 0),
        "not_decision_grade": sorted(set(limits)),
    }


def table(report: dict[str, Any]) -> str:
    lines = [f"{'group':<26}{'n':>5}" + "".join(f"{s:>22}" for s in SCORES)]
    for group, s in sorted(report["scores"].items()):
        cells = (
            f"{s[n]['mean']:.2f} [{s[n]['low']:.2f}, {s[n]['high']:.2f}]" if n in s else "-"
            for n in SCORES
        )
        lines.append(f"{group:<26}{s['questions']:>5}" + "".join(f"{c:>22}" for c in cells))
    lines += [
        f"no_answer_auc: {report['no_answer_auc']}",
        f"lost_by_chunking: {report['lost_by_chunking']}",
        f"failed_documents: {report['failed_documents']}",
        f"operation: {report['operation']}",
    ]
    return "\n".join(lines)


def warn(limits: Sequence[str]) -> None:
    if limits:
        print("NOT A BASIS FOR DECISIONS: " + "; ".join(limits))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("check", "seal", "measure"):
        commands.add_parser(name).add_argument("dataset", type=Path)
    m = commands.choices["measure"]
    m.add_argument("--model", required=True, choices=[*sorted(CATALOG), "fake"])
    m.add_argument("--chunker", choices=CHUNKERS, default="structure")
    m.add_argument("--split", choices=("tune", "test", "all"), default="tune")
    m.add_argument("--models", type=Path, default=MODELS)
    m.add_argument("--out", type=Path)
    c = commands.add_parser("compare")
    c.add_argument("baseline", type=Path)
    c.add_argument("candidate", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "seal":
            seal(args.dataset)
        if args.command in ("check", "seal"):
            data = load(args.dataset)
            print(f"valid: {len(data.documents)} documents, {len(data.queries)} questions")
            warn(data.problems())
        elif args.command == "measure":
            data = load(args.dataset)
            report = measure(data, args.model, args.chunker, args.split, args.models)
            name = f"{data.manifest.name}-{args.model}-{report['chunk_profile']}-{args.split}.json"
            out = args.out or RESULTS / name
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(report, ensure_ascii=False, indent=1) + "\n", "utf-8")
            print(table(report))
            warn(report["not_decision_grade"])
            print(f"saved: {out}")
        else:
            files = (args.baseline, args.candidate)
            result = compare(*(json.loads(p.read_text("utf-8")) for p in files))
            print(json.dumps(result, indent=1))
            warn(result["not_decision_grade"])
    except (OSError, ValueError, DatasetError) as exc:
        print(f"failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
