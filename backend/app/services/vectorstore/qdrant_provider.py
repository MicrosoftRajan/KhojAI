"""Qdrant connection management.

Client construction and a health probe. Everything about chunk vectors is in ``chunk_index``.
"""

from __future__ import annotations

from qdrant_client import AsyncQdrantClient

from app.config import QdrantSettings


def create_qdrant_client(settings: QdrantSettings) -> AsyncQdrantClient:
    api_key = settings.qdrant_api_key.get_secret_value() if settings.qdrant_api_key else None
    return AsyncQdrantClient(
        url=settings.qdrant_url,
        api_key=api_key,
        timeout=settings.qdrant_timeout_s,
        prefer_grpc=False,
        # Avoids a network call at construction; server/client versions are pinned in
        # compose and the lockfile, and verified by the integration test.
        check_compatibility=False,
    )


async def ping(client: AsyncQdrantClient) -> None:
    # An authenticated call: also proves the API key is accepted.
    await client.get_collections()
