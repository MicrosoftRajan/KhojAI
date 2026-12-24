"""Chooses the passages the model may see. Pure functions."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass

from app.db.repositories.search import Passage
from app.services.chunking.normalise import clean_line
from app.services.rag.retrieval import Candidate

MAX_PASSAGES = 8
MAX_TOKENS = 3000  # as counted when the chunk was made


@dataclass(frozen=True)
class Evidence:
    """``id`` and ``document`` are labels for one request. Real ids and file names stay here."""

    id: str
    document: str
    passage: Passage


def relevant(candidates: Sequence[Candidate], min_similarity: float | None) -> bool:
    """False if nothing found is close enough to be worth asking the model. An exact amount, date
    or section number counts whatever its similarity. None: no calibrated value, so no check."""
    if not candidates or min_similarity is None:
        return bool(candidates)
    return any(
        c.exact or (c.similarity is not None and c.similarity >= min_similarity) for c in candidates
    )


def select(workspace_id: uuid.UUID, candidates: Sequence[Candidate]) -> list[Evidence]:
    """The best passages that fit, whole, in reading order."""
    if any(c.passage.workspace_id != workspace_id for c in candidates):
        raise RuntimeError("passage of another workspace")  # a bug: answer nothing
    chosen: list[tuple[Passage, str]] = []
    left = MAX_TOKENS
    for candidate in candidates:
        passage = candidate.passage
        text = f" {clean_line(passage.content)} "
        # Only text that is contained word for word is redundant. "Almost the same" may be the
        # one digit or "not" in which two versions of a rule differ.
        if passage.token_count > left or any(text in other for _, other in chosen):
            continue
        chosen.append((passage, text))
        left -= passage.token_count
        if len(chosen) == MAX_PASSAGES:
            break
    documents = list(dict.fromkeys(p.document_id for p, _ in chosen))
    ordered = sorted(
        (p for p, _ in chosen), key=lambda p: (documents.index(p.document_id), p.sequence)
    )
    return [
        Evidence(f"E{n}", f"D{documents.index(p.document_id) + 1}", p)
        for n, p in enumerate(ordered, 1)
    ]
