"""Chooses the provider a service is configured for."""

from __future__ import annotations

import logging

from app.config import EmbedderSettings
from app.services.embeddings.base import EmbeddingProvider
from app.services.embeddings.fake import FakeEmbeddingProvider
from app.services.embeddings.socket_provider import SocketEmbeddingProvider

logger = logging.getLogger("patramiq.embedding")


def build_embedder(
    settings: EmbedderSettings, *, timeout_s: float = 60.0, tries: int = 3
) -> EmbeddingProvider:
    if settings.embedding_provider == "fake":
        logger.warning("fake_embedder_active: search results are meaningless")
        return FakeEmbeddingProvider()
    return SocketEmbeddingProvider(
        settings.embedding_model, settings.embedder_socket, timeout_s=timeout_s, tries=tries
    )
