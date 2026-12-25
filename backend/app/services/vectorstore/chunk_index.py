"""The only module that reads or writes chunk vectors in Qdrant (tests enforce this).

Qdrant holds no text. A hit is only a hint: callers must load the chunk from PostgreSQL under
RLS before using it. Rules kept here:
- every read names one workspace (strict mode rejects others, but not reads by id, which this
  module therefore never offers);
- Qdrant accepts deletions by filter without a tenant, so deletions name exact point ids.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any

from qdrant_client import AsyncQdrantClient, models
from qdrant_client.http.exceptions import ResponseHandlingException, UnexpectedResponse

from app.db.models import EmbeddingSpace

QUERY_LIMIT = 256  # strict mode: also the page size of scrolling
_WORKSPACE, _DOCUMENT = "workspace_id", "document_id"


class VectorStoreError(Exception):
    """``code`` is safe to store and log; Qdrant's own message is not kept."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class ChunkPoint:
    chunk_id: uuid.UUID
    workspace_id: uuid.UUID
    document_id: uuid.UUID
    source_job_id: uuid.UUID
    space_id: uuid.UUID
    chunk_profile: str
    sequence: int
    page_start: int
    page_end: int
    kind: str
    vector: Sequence[float]


@dataclass(frozen=True)
class Hit:
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    score: float


async def _call[T](request: Awaitable[T]) -> T:
    try:
        return await request
    except UnexpectedResponse as exc:
        denied = exc.status_code in (401, 403)
        raise VectorStoreError(
            "vector_store_denied" if denied else "vector_store_refused"
        ) from None
    except (ResponseHandlingException, OSError):
        raise VectorStoreError("vector_store_unavailable") from None


def _match(key: str, value: uuid.UUID) -> models.FieldCondition:
    return models.FieldCondition(key=key, match=models.MatchValue(value=str(value)))


def _collection_settings(dimension: int) -> dict[str, Any]:
    return {
        "vectors_config": models.VectorParams(size=dimension, distance=models.Distance.COSINE),
        # No global graph: every search is for one workspace, which gets its own.
        "hnsw_config": models.HnswConfigDiff(m=0, payload_m=16),
        "strict_mode_config": models.StrictModeConfig(
            enabled=True,
            require_tenant_filter=True,
            unindexed_filtering_retrieve=False,
            unindexed_filtering_update=False,
            max_query_limit=QUERY_LIMIT,
        ),
    }


async def create_collection(admin: AsyncQdrantClient, name: str, dimension: int) -> None:
    """Operations only: needs the admin key. Does nothing if the collection is already right."""
    if not await _call(admin.collection_exists(name)):
        await _call(admin.create_collection(name, **_collection_settings(dimension)))
    for key, tenant in ((_WORKSPACE, True), (_DOCUMENT, None)):
        schema = models.UuidIndexParams(type=models.UuidIndexType.UUID, is_tenant=tenant)
        await _call(admin.create_payload_index(name, key, schema, wait=True))
    await ChunkIndex(admin, name, dimension).verify()


class ChunkIndex:
    def __init__(self, client: AsyncQdrantClient, collection: str, dimension: int) -> None:
        self._client = client
        self._collection = collection
        self._dimension = dimension

    async def verify(self) -> None:
        """Refuses a collection of another size, or without its tenant protection."""
        info = await _call(self._client.get_collection(self._collection))
        vectors, strict = info.config.params.vectors, info.config.strict_mode_config
        tenant = info.payload_schema.get(_WORKSPACE)
        if not (
            isinstance(vectors, models.VectorParams)
            and vectors.size == self._dimension
            and vectors.distance == models.Distance.COSINE
            and strict is not None
            and strict.enabled
            and strict.require_tenant_filter
            and tenant is not None
            and getattr(tenant.params, "is_tenant", False)
            and _DOCUMENT in info.payload_schema
        ):
            raise VectorStoreError("vector_store_misconfigured")

    async def upsert(self, points: Sequence[ChunkPoint]) -> None:
        rows = [
            models.PointStruct(
                id=str(p.chunk_id),
                vector=list(p.vector),
                payload={
                    _WORKSPACE: str(p.workspace_id),
                    _DOCUMENT: str(p.document_id),
                    "chunk_id": str(p.chunk_id),
                    "source_job_id": str(p.source_job_id),
                    "space_id": str(p.space_id),
                    "chunk_profile": p.chunk_profile,
                    "sequence": p.sequence,
                    "page_start": p.page_start,
                    "page_end": p.page_end,
                    "kind": p.kind,
                },
            )
            for p in points
        ]
        await _call(self._client.upsert(self._collection, rows, wait=True))

    async def points(
        self, workspace_id: uuid.UUID, document_id: uuid.UUID | None = None
    ) -> dict[uuid.UUID, uuid.UUID | None]:
        """Every point of a workspace, or of one of its documents: {point id: document id}."""
        must: list[models.Condition] = [_match(_WORKSPACE, workspace_id)]
        if document_id is not None:
            must.append(_match(_DOCUMENT, document_id))
        found: dict[uuid.UUID, uuid.UUID | None] = {}
        offset: Any = None
        while True:
            records, offset = await _call(
                self._client.scroll(
                    self._collection,
                    scroll_filter=models.Filter(must=must),
                    limit=QUERY_LIMIT,
                    offset=offset,
                    with_payload=[_DOCUMENT],
                )
            )
            for r in records:
                found[_uuid(r.id)] = _document(r.payload)
            if offset is None:
                return found

    async def delete(self, ids: Sequence[uuid.UUID]) -> None:
        for i in range(0, len(ids), QUERY_LIMIT):
            selector = models.PointIdsList(points=[str(x) for x in ids[i : i + QUERY_LIMIT]])
            await _call(self._client.delete(self._collection, selector, wait=True))

    async def total(self) -> int:
        """Exact enough for a report: counts across all workspaces cannot be filtered."""
        info = await _call(self._client.get_collection(self._collection))
        return info.points_count or 0

    async def search(
        self,
        workspace_id: uuid.UUID,
        document_ids: Sequence[uuid.UUID],
        vector: Sequence[float],
        limit: int,
    ) -> list[Hit]:
        """Nearest chunks of these documents of this workspace, best first."""
        if len(vector) != self._dimension:
            raise VectorStoreError("vector_dimension")
        if not document_ids:
            return []
        documents = models.MatchAny(any=[str(d) for d in document_ids])
        response = await _call(
            self._client.query_points(
                self._collection,
                query=list(vector),
                query_filter=models.Filter(
                    must=[
                        _match(_WORKSPACE, workspace_id),
                        models.FieldCondition(key=_DOCUMENT, match=documents),
                    ]
                ),
                limit=limit,
                with_payload=[_DOCUMENT],
                with_vectors=False,
            )
        )
        hits = []
        for p in response.points:
            document = _document(p.payload)
            if document is not None:
                hits.append(Hit(_uuid(p.id), document, p.score))
        # Qdrant returns equal scores in any order, which would change ranks between searches.
        return sorted(hits, key=lambda h: (-h.score, h.chunk_id))


def index_opener(client: AsyncQdrantClient) -> Callable[[EmbeddingSpace], ChunkIndex]:
    """Each space has its own collection. Callers never hold the client itself."""
    return lambda space: ChunkIndex(client, space.collection, space.dimension)


def _uuid(value: object) -> uuid.UUID:
    try:
        return uuid.UUID(str(value))
    except ValueError:
        raise VectorStoreError("vector_store_foreign_point") from None


def _document(payload: dict[str, Any] | None) -> uuid.UUID | None:
    try:
        return uuid.UUID(str((payload or {}).get(_DOCUMENT)))
    except ValueError:
        return None
