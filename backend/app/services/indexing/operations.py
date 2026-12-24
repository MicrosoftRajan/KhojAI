"""Operator actions on embedding spaces and the vector index. Never used by the API or the
workers: needs the migrator role and, for collections, Qdrant's admin key.

A model change: create a space (``building``: it receives every new document), ``backfill``,
evaluate, ``activate``. The previous space goes back to ``building`` and stays complete, so
activating it again is the rollback. ``retire`` it when it is no longer needed.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from qdrant_client import AsyncQdrantClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from app.services.embeddings.catalog import EmbeddingSpec
from app.services.vectorstore.chunk_index import ChunkIndex, create_collection

# The newest finished extraction of every live document: what a space should contain.
_WANTED = """
    SELECT DISTINCT ON (d.id) d.id AS document_id, d.workspace_id, p.id AS source_job_id
      FROM documents d
      JOIN processing_jobs p ON p.document_id = d.id AND p.status = 'completed'
     WHERE d.deleted_at IS NULL
     ORDER BY d.id, p.finished_at DESC, p.id
"""
# Queued work for a space, unless the document already has an active job there.
_ENQUEUE = """
    INSERT INTO embedding_jobs
        (id, document_id, workspace_id, space_id, source_job_id, operation)
    SELECT gen_random_uuid(), w.document_id, w.workspace_id, :space, w.source_job_id, 'index'
      FROM ({wanted}) w WHERE {condition}
    ON CONFLICT DO NOTHING
"""
_NOT_DONE = """NOT EXISTS (
    SELECT 1 FROM embedding_jobs j
     WHERE j.space_id = :space AND j.source_job_id = w.source_job_id
       AND j.operation = 'index' AND j.status = 'completed')"""


class OperationError(Exception):
    """Message for the operator. Holds no secrets or document content."""


@dataclass(frozen=True)
class Space:
    id: uuid.UUID
    slug: str
    collection: str
    dimension: int
    status: str


async def _space(conn: AsyncConnection, slug: str) -> Space:
    row = (
        await conn.execute(
            text(
                "SELECT id, slug, collection, dimension, status FROM embedding_spaces "
                "WHERE slug = :slug FOR UPDATE"
            ),
            {"slug": slug},
        )
    ).one_or_none()
    if row is None:
        raise OperationError(f"unknown space: {slug}")
    return Space(*row)


async def list_spaces(engine: AsyncEngine) -> list[tuple[Space, int]]:
    """Every space, with the number of documents still missing from it."""
    async with engine.connect() as conn:
        rows = await conn.execute(
            text("SELECT id, slug, collection, dimension, status FROM embedding_spaces ORDER BY 2")
        )
        return [(s, await _missing(conn, s.id)) for s in [Space(*r) for r in rows]]


async def _missing(conn: AsyncConnection, space_id: uuid.UUID) -> int:
    sql = f"SELECT count(*) FROM ({_WANTED}) w WHERE {_NOT_DONE}"  # noqa: S608  # nosec B608
    return int((await conn.execute(text(sql), {"space": space_id})).scalar_one())


def names(model: str, spec: EmbeddingSpec, version: int) -> tuple[str, str]:
    return f"{model}-v{version}", f"chunks__{model}__d{spec.dimension}__v{version}"


async def create_space(
    engine: AsyncEngine, admin: AsyncQdrantClient, model: str, spec: EmbeddingSpec, version: int = 1
) -> Space:
    """Collection first: a space without one would only collect failing jobs. Repeatable."""
    slug, collection = names(model, spec, version)
    await create_collection(admin, collection, spec.dimension)
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO embedding_spaces (id, slug, provider, model_id, model_revision, "
                "dimension, encoding_version, collection) VALUES (gen_random_uuid(), :slug, "
                ":provider, :model, :revision, :dimension, :encoding, :collection) "
                "ON CONFLICT (slug) DO NOTHING"
            ),
            {
                "slug": slug,
                "provider": spec.provider,
                "model": spec.model_id,
                "revision": spec.model_revision,
                "dimension": spec.dimension,
                "encoding": spec.encoding_version,
                "collection": collection,
            },
        )
        same = await conn.execute(
            text(
                "SELECT 1 FROM embedding_spaces WHERE slug = :slug AND model_revision = :revision "
                "AND encoding_version = :encoding AND dimension = :dimension"
            ),
            {
                "slug": slug,
                "revision": spec.model_revision,
                "encoding": spec.encoding_version,
                "dimension": spec.dimension,
            },
        )
        if same.scalar() is None:
            raise OperationError(f"{slug} exists with another model revision: use a new version")
        return await _space(conn, slug)


async def backfill(engine: AsyncEngine, slug: str) -> int:
    """Queue every document that this space does not have yet."""
    async with engine.begin() as conn:
        space = await _space(conn, slug)
        if space.status == "retired":
            raise OperationError("a retired space cannot be filled")
        sql = _ENQUEUE.format(wanted=_WANTED, condition=_NOT_DONE)
        return (await conn.execute(text(sql), {"space": space.id})).rowcount


async def activate(engine: AsyncEngine, slug: str, *, allow_missing: bool = False) -> int:
    """Search this space from now on. Returns the number of documents missing from it."""
    async with engine.begin() as conn:
        # Also serialises two operators.
        await conn.execute(text("LOCK TABLE embedding_spaces IN SHARE ROW EXCLUSIVE MODE"))
        space = await _space(conn, slug)
        if space.status == "retired":
            raise OperationError("a retired space cannot be activated")
        missing = await _missing(conn, space.id)
        if missing and not allow_missing:
            raise OperationError(f"{missing} documents are not indexed in {slug} yet")
        for status, condition in (("building", "status = 'active'"), ("active", "id = :id")):
            await conn.execute(
                text(
                    f"UPDATE embedding_spaces SET status = '{status}', updated_at = now() "  # noqa: S608  # nosec B608
                    f"WHERE {condition}"
                ),
                {"id": space.id} if ":id" in condition else {},
            )
        return missing


async def retire(engine: AsyncEngine, slug: str) -> None:
    """Stop indexing into a space. Its vectors stay until the collection is dropped by hand."""
    async with engine.begin() as conn:
        space = await _space(conn, slug)
        if space.status == "active":
            raise OperationError("activate another space first")
        await conn.execute(
            text(
                "UPDATE embedding_spaces SET status = 'retired', updated_at = now() WHERE id = :id"
            ),
            {"id": space.id},
        )
        await conn.execute(
            text(
                "UPDATE embedding_jobs SET status = 'cancelled', error_code = 'space_retired', "
                "lease_token_hash = NULL, lease_expires_at = NULL, finished_at = now(), "
                "updated_at = now() WHERE space_id = :id AND operation = 'index' "
                "AND status IN ('queued', 'processing')"
            ),
            {"id": space.id},
        )


@dataclass
class IndexReport:
    orphans: int = 0  # vectors without a chunk
    incomplete: int = 0  # documents with chunks that have no vector
    failed_purges: int = 0
    unattributed: int = 0  # vectors of no known workspace


async def reconcile_index(
    engine: AsyncEngine, client: AsyncQdrantClient, slug: str, *, apply: bool
) -> IndexReport:
    """Compare PostgreSQL with Qdrant in both directions. Dry run unless ``apply``."""
    report = IndexReport()
    async with engine.begin() as conn:
        space = await _space(conn, slug)
    index = ChunkIndex(client, space.collection, space.dimension)
    async with engine.connect() as conn:
        workspaces = (await conn.execute(text("SELECT id FROM workspaces"))).scalars().all()

    seen = 0
    for workspace in workspaces:
        params = {"space": space.id, "ws": workspace}
        # The order matters while the indexer runs. Finished work is read before the vectors,
        # and chunks (always saved before their vectors) after them, so neither looks wrong.
        async with engine.connect() as conn:
            finished = (
                await conn.execute(
                    text(
                        "SELECT DISTINCT c.id, c.document_id FROM document_chunks c "
                        "JOIN embedding_jobs j ON j.source_job_id = c.source_job_id "
                        "AND j.chunk_profile = c.chunk_profile AND j.space_id = :space "
                        "AND j.operation = 'index' AND j.status = 'completed' "
                        "WHERE c.workspace_id = :ws"
                    ),
                    params,
                )
            ).all()
        points = await index.points(workspace)
        seen += len(points)
        async with engine.connect() as conn:
            chunks = {
                (r.id, r.document_id)
                for r in await conn.execute(
                    text("SELECT id, document_id FROM document_chunks WHERE workspace_id = :ws"),
                    params,
                )
            }
        orphans = [p for p, document in points.items() if (p, document) not in chunks]
        report.orphans += len(orphans)
        gaps = {r.document_id for r in finished if r.id not in points or r.id in set(orphans)}
        report.incomplete += len(gaps)
        if apply and orphans:
            await index.delete(orphans)
        if apply and gaps and space.status != "retired":
            condition = "w.document_id = ANY(:documents)"
            sql = _ENQUEUE.format(wanted=_WANTED, condition=condition)
            async with engine.begin() as conn:
                await conn.execute(text(sql), {"space": space.id, "documents": list(gaps)})

    report.unattributed = max(0, await index.total() - seen) if not apply else 0
    failed = "space_id = :space AND operation = 'purge' AND status = 'failed'"
    async with engine.begin() as conn:
        sql = f"SELECT count(*) FROM embedding_jobs WHERE {failed}"  # noqa: S608  # nosec B608
        report.failed_purges = (await conn.execute(text(sql), {"space": space.id})).scalar_one()
        if apply and report.failed_purges:
            await conn.execute(
                text(
                    "UPDATE embedding_jobs SET status = 'queued', attempts = 0, "  # noqa: S608  # nosec B608
                    "error_code = NULL, finished_at = NULL, run_after = now(), "
                    f"updated_at = now() WHERE {failed}"
                ),
                {"space": space.id},
            )
    return report
