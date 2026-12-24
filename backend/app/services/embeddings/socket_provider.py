"""Client of the embedder container. It has no network, so a Unix socket is the only way in."""

from __future__ import annotations

import array
import asyncio
import dataclasses
import json
import random
import socket
import struct
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from anyio import to_thread

from app.services.embeddings.base import (
    MAX_BATCH,
    Embedding,
    EmbeddingError,
    check_vectors,
)
from app.services.embeddings.catalog import CATALOG, EmbeddingSpec

_MAX_HEAD = 4096
_ERRORS = {
    "refused": ("embedding_refused", False),
    "too_long": ("embedding_too_long", False),
    "busy": ("embedder_busy", True),
    "failed": ("embedding_failed", True),
}


def _exchange(path: Path, request: dict[str, Any], timeout_s: float, body_size: int) -> Any:
    deadline = time.monotonic() + timeout_s
    raw = json.dumps(request).encode()
    data = bytearray()
    limit = _MAX_HEAD + body_size
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(timeout_s)
        conn.connect(str(path))
        conn.sendall(struct.pack(">I", len(raw)) + raw)
        while len(data) <= limit:
            conn.settimeout(max(0.001, deadline - time.monotonic()))
            block = conn.recv(1 << 16)
            if not block:
                break
            data += block
    head, newline, body = bytes(data).partition(b"\n")
    if not newline or len(data) > limit:
        raise ValueError
    return json.loads(head), body


class SocketEmbeddingProvider:
    def __init__(
        self,
        model: str,
        socket_path: Path,
        *,
        timeout_s: float = 60.0,
        tries: int = 3,
        backoff_s: float = 0.5,
    ) -> None:
        self._spec = CATALOG[model].spec
        self._path = socket_path
        self._timeout_s = timeout_s
        self._tries = tries
        self._backoff_s = backoff_s

    @property
    def spec(self) -> EmbeddingSpec:
        return self._spec

    async def _ask(self, request: dict[str, Any], count: int = 0) -> tuple[dict[str, Any], bytes]:
        try:
            head, body = await to_thread.run_sync(
                _exchange,
                self._path,
                request,
                self._timeout_s,
                count * self._spec.dimension * 4,
                abandon_on_cancel=True,
            )
        except OSError:  # includes TimeoutError and a missing socket
            raise EmbeddingError("embedder_unavailable", retryable=True) from None
        except ValueError:
            raise EmbeddingError("embedder_unavailable", retryable=True) from None
        status = head.get("status") if isinstance(head, dict) else None
        if status != "ok":
            code, retryable = _ERRORS.get(str(status), ("embedder_unavailable", True))
            raise EmbeddingError(code, retryable=retryable)
        return head, body

    async def _embed_once(self, kind: str, texts: Sequence[str]) -> list[Embedding]:
        request = {"op": "embed", "kind": kind, "texts": list(texts)}
        head, body = await self._ask(request, len(texts))
        dimension, tokens = self._spec.dimension, head.get("tokens")
        if head.get("dimension") != dimension:
            raise EmbeddingError("embedding_dimension", retryable=False)
        if (
            len(body) != len(texts) * dimension * 4
            or not isinstance(tokens, list)
            or len(tokens) != len(texts)
            or not all(type(t) is int and 0 < t <= self._spec.max_tokens for t in tokens)
        ):
            raise EmbeddingError("embedding_count", retryable=False)
        values = array.array("f", body)
        if sys.byteorder == "big":
            values.byteswap()
        vectors = [values[i : i + dimension].tolist() for i in range(0, len(values), dimension)]
        check_vectors(vectors, len(texts), self._spec)
        return [Embedding(v, t) for v, t in zip(vectors, tokens, strict=True)]

    async def _embed(self, kind: str, texts: Sequence[str]) -> list[Embedding]:
        for attempt in range(1, self._tries + 1):
            try:
                return await self._embed_once(kind, texts)
            except EmbeddingError as exc:
                if not exc.retryable or attempt == self._tries:
                    raise
                if exc.code == "embedding_failed" and len(texts) > 1:
                    # Possibly out of memory: two smaller batches.
                    middle = len(texts) // 2
                    first = await self._embed_once(kind, texts[:middle])
                    return first + await self._embed_once(kind, texts[middle:])
            pause = self._backoff_s * 2 ** (attempt - 1)
            await asyncio.sleep(pause * random.uniform(0.5, 1.5))  # noqa: S311  # nosec B311
        raise AssertionError("unreachable")

    async def embed_documents(self, texts: Sequence[str]) -> list[Embedding]:
        if not 1 <= len(texts) <= MAX_BATCH:
            raise ValueError("invalid batch size")
        return await self._embed("document", texts)

    async def embed_query(self, text: str) -> Embedding:
        return (await self._embed("query", [text]))[0]

    async def verify(self) -> None:
        head, _ = await self._ask({"op": "health"})
        if head.get("spec") != dataclasses.asdict(self._spec):
            raise EmbeddingError("embedder_wrong_model", retryable=False)
