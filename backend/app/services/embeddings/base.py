"""Provider interface, shared by the indexer (documents) and the API (questions)."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from app.services.embeddings.catalog import EmbeddingSpec

Vector = Sequence[float]
MAX_BATCH = 16


class EmbeddingError(Exception):
    """``code`` is safe to store and log. ``retryable``: the same call may work later."""

    def __init__(self, code: str, *, retryable: bool) -> None:
        super().__init__(code)
        self.code = code
        self.retryable = retryable


@dataclass(frozen=True)
class Embedding:
    vector: Vector
    tokens: int  # as counted by the model's own tokenizer, prefix included


class EmbeddingProvider(Protocol):
    @property
    def spec(self) -> EmbeddingSpec: ...

    async def embed_documents(self, texts: Sequence[str]) -> list[Embedding]:
        """At most ``MAX_BATCH`` texts. All of them, in order, or ``EmbeddingError``."""

    async def embed_query(self, text: str) -> Embedding: ...

    async def verify(self) -> None:
        """Raises unless the provider is up and serves exactly ``spec``."""


def check_vectors(vectors: Sequence[Vector], count: int, spec: EmbeddingSpec) -> None:
    """A wrong vector would be stored silently and found by nobody."""
    if len(vectors) != count:
        raise EmbeddingError("embedding_count", retryable=False)
    for vector in vectors:
        if len(vector) != spec.dimension:
            raise EmbeddingError("embedding_dimension", retryable=False)
        # NaN and infinity fail this comparison as well.
        if not 0.99 < math.sqrt(math.fsum(x * x for x in vector)) < 1.01:
            raise EmbeddingError("embedding_invalid", retryable=False)
