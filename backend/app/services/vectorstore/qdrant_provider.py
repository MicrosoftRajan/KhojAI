"""Qdrant connection management.

Phase 1 scope: client construction and a health probe. Collection management and
tenant-filtered search are added in Phase 5/6 behind ``vectorstore.base``.
"""

from __future__ import annotations

from qdrant_client import AsyncQdrantClient

from app.config import Settings


def create_qdrant_client(settings: Settings) -> AsyncQdrantClient:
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
