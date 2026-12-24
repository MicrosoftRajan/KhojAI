"""The chunkers under comparison: the product's own, and a fixed-size control."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass

from app.services.chunking.base import CHUNK_PROFILE, ChunkLimits, Element
from app.services.chunking.normalise import clean_text
from app.services.chunking.structure import chunk_document
from app.services.chunking.tokens import TokenCounter, cost

CHUNKERS = ("structure", "fixed")


@dataclass(frozen=True)
class Piece:
    document: str
    text: str
    elements: frozenset[uuid.UUID]


def profile(chunker: str) -> str:
    return CHUNK_PROFILE if chunker == "structure" else "fixed-v1"


def structure(
    document: str, elements: Sequence[Element], pages: int, counter: TokenCounter
) -> list[Piece]:
    result = chunk_document(elements, pages, counter)
    return [
        Piece(document, c.content, frozenset(s.element_id for s in c.sources))
        for c in result.chunks
    ]


def _plain(element: Element) -> str:
    """Element text as a chunker without any knowledge of structure would see it."""
    data = element.data or {}
    lines = [element.text] if element.text else []
    if "rows" in data:
        lines = [data.get("caption") or "", " ".join(data["columns"])]
        lines += [" ".join(row) for row in data["rows"]]
    elif "series" in data:
        lines = [data.get("caption") or "", data.get("description") or ""]
        lines += [f"{a} {b or ''}" for s in data["series"] for a, b in s["points"]]
    return clean_text("\n".join(line for line in lines if line.strip()))


def fixed(
    document: str,
    elements: Sequence[Element],
    counter: TokenCounter,
    size: int = ChunkLimits.target,
    overlap: int = ChunkLimits.overlap,
) -> list[Piece]:
    """Words in reading order, cut every ``size`` tokens, with an overlap."""
    words = [(w, cost(counter, w), e.id) for e in elements for w in _plain(e).split()]
    pieces, start = [], 0
    while start < len(words):
        end, used = start, 0
        while end < len(words) and (end == start or used + words[end][1] <= size):
            used += words[end][1]
            end += 1
        part = words[start:end]
        pieces.append(
            Piece(document, " ".join(w for w, _, _ in part), frozenset(e for *_, e in part))
        )
        if end == len(words):
            break
        back, kept = end, 0
        while back - 1 > start and kept + words[back - 1][1] <= overlap:
            back -= 1
            kept += words[back][1]
        start = back
    return pieces
