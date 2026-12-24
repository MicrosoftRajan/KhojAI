"""Chunking types and limits. The chunker is a pure function: extracted elements in, chunks
out, with no I/O, no clock and no randomness, so the same input always gives the same chunks.

All text is untrusted document content. Errors carry a code, never text.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from app.db.models import ElementKind
from app.db.repositories.indexing import ChunkData, SourcePage

# Stored with every chunk. Change it whenever rules, limits or the tokenizer change what comes
# out: tests/unit/test_chunking.py pins the output of this profile.
CHUNK_PROFILE = "structure-v1"


@dataclass(frozen=True)
class ChunkLimits:
    """In tokens of the pinned tokenizer. ``maximum`` leaves room in E5's 512 for its prefix
    and special tokens."""

    target: int = 320
    maximum: int = 448
    minimum: int = 64  # smaller text pieces join a neighbour in the same section
    header: int = 64  # section path, and separately a table's caption
    label: int = 32  # repeated column or row label
    overlap: int = 48  # whole sentences, only inside one split paragraph
    max_chunks: int = 10_000


class ChunkingError(Exception):
    """``code`` is safe to store and log."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Element:
    id: uuid.UUID
    page_number: int
    kind: ElementKind
    text: str = ""
    heading_level: int | None = None
    data: dict[str, Any] | None = None


@dataclass(frozen=True)
class ChunkingResult:
    chunks: Sequence[ChunkData]
    skipped: int  # malformed elements left out


def elements_of(pages: Iterable[SourcePage]) -> list[Element]:
    """Reading order: page number, then position (as loaded)."""
    return [
        Element(
            id=e.id,
            page_number=page.page_number,
            kind=ElementKind(e.kind),
            text=e.text,
            heading_level=e.heading_level,
            data=e.data,
        )
        for page in pages
        for e in page.elements
    ]
