"""Indexer process: chunks, embeds and indexes finished extractions, and purges vectors.

    python -m app.workers.indexer [--healthcheck]

Holds its own database password and a Qdrant token for the chunk collections: no document
storage, signing keys or admin key. Starts only with the exact model its space was made for.
"""

from __future__ import annotations

import asyncio
import logging
import sys

from app.core.logging import configure_logging
from app.db.models import EmbeddingSpace
from app.db.session import create_engine, create_session_factory
from app.services.chunking.tokens import FileTokenCounter
from app.services.embeddings.base import EmbeddingError, EmbeddingProvider
from app.services.embeddings.fake import FakeEmbeddingProvider
from app.services.embeddings.socket_provider import SocketEmbeddingProvider
from app.services.indexing.pipeline import IndexingPipeline
from app.services.vectorstore.chunk_index import ChunkIndex
from app.services.vectorstore.qdrant_provider import create_qdrant_client
from app.workers import runtime
from app.workers.settings import IndexerSettings

logger = logging.getLogger("patramiq.indexing")


def build_embedder(settings: IndexerSettings) -> EmbeddingProvider:
    if settings.embedding_provider == "fake":
        logger.warning("fake_embedder_active: search results are meaningless")
        return FakeEmbeddingProvider()
    return SocketEmbeddingProvider(settings.embedding_model, settings.embedder_socket)


async def _wait_for_embedder(embedder: EmbeddingProvider, stop: asyncio.Event) -> None:
    """A stopped embedder is waited for. A wrong one is a configuration error: exit."""
    while not stop.is_set():
        try:
            await embedder.verify()
            return
        except EmbeddingError as exc:
            if not exc.retryable:
                raise
            logger.warning("waiting_for_embedder", extra={"reason": exc.code})
            await runtime.sleep(stop, runtime.ERROR_PAUSE_S)


async def main() -> None:
    settings = IndexerSettings()
    configure_logging(settings.log_level)
    stop = runtime.stop_on_signals()
    counter = FileTokenCounter(settings.tokenizer_path)
    embedder = build_embedder(settings)
    await _wait_for_embedder(embedder, stop)
    engine = create_engine(settings, "patramiq-indexer")
    client = create_qdrant_client(settings)

    def open_index(space: EmbeddingSpace) -> ChunkIndex:
        return ChunkIndex(client, space.collection, space.dimension)

    pipeline = IndexingPipeline(
        create_session_factory(engine), counter, embedder, open_index, settings.lease_s
    )
    try:
        await runtime.serve(pipeline.run_once, stop, settings.poll_interval_s)
    finally:
        await client.close()
        await engine.dispose()


if __name__ == "__main__":
    if sys.argv[1:] == ["--healthcheck"]:
        raise SystemExit(runtime.healthcheck())
    asyncio.run(main())
