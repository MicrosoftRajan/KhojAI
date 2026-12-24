"""Deterministic vectors without a model: DEVELOPMENT AND TESTS ONLY (settings refuse it in
staging and production). Texts sharing words are similar; nothing else is understood."""

from __future__ import annotations

import hashlib
import math
from collections.abc import Sequence

from app.services.embeddings.base import Embedding, EmbeddingError
from app.services.embeddings.catalog import EmbeddingSpec

FAKE_SPEC = EmbeddingSpec("fake", "patramiq/fake-words", "1", 64, 512, "words-v1")


class FakeEmbeddingProvider:
    spec = FAKE_SPEC

    def _one(self, text: str) -> Embedding:
        words = text.lower().split()
        if not words:
            raise EmbeddingError("embedding_refused", retryable=False)
        if len(words) > self.spec.max_tokens:
            raise EmbeddingError("embedding_too_long", retryable=False)
        vector = [0.01] * self.spec.dimension  # never zero
        for word in words:
            digest = hashlib.sha256(word.strip(".,?!।:;()").encode()).digest()
            vector[digest[0] % self.spec.dimension] += 1 if digest[1] & 1 else -1
        norm = math.sqrt(math.fsum(x * x for x in vector))
        return Embedding([x / norm for x in vector], len(words))

    async def embed_documents(self, texts: Sequence[str]) -> list[Embedding]:
        return [self._one(t) for t in texts]

    async def embed_query(self, text: str) -> Embedding:
        return self._one(text)

    async def verify(self) -> None: ...
