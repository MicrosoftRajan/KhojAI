"""Processing endpoints against real Postgres: roles, tenant isolation, limits and content."""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.logging import JsonFormatter
from app.db.session import create_session_factory
from app.services.documents.rendering import RenderedPage
from app.services.parsing.base import ParsingError, ProviderPage
from app.services.parsing.fixture import FixtureParser
from app.services.processing.pipeline import IngestionPipeline, PipelineLimits
from tests import pdf_fixtures as fx
from tests.integration.conftest import ApiFactory, User
from tests.integration.test_documents import World, _world, scalar, upload, world  # noqa: F401
from tests.integration.test_processing import worker_engine  # noqa: F401 - fixture

pytestmark = pytest.mark.integration

CANARY = "canary-गोपनीय-91"
ROUTES = [
    ("POST", "/process", True),
    ("GET", "/processing", False),
    ("POST", "/processing/cancel", True),
    ("GET", "/pages", False),
    ("GET", "/pages/1", False),
]


async def call(
    user: User, doc: str, path: str, method: str = "GET", **params: Any
) -> httpx.Response:
    url = f"/api/v1/documents/{doc}{path}"
    return await user.client.request(method, url, headers=user.auth, params=params)


async def add(w: World, pages: int = 3, salt: bytes = b"p") -> str:
    r = await upload(w.editor, w.wa, fx.valid_pdf(pages, salt=salt))
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


async def extract(engine: AsyncEngine, script: dict[int, Any] | None = None) -> bool:
    """One run of the real pipeline with fake input and rendering."""

    async def open_input(_: str) -> int:
        import os

        return os.open(os.devnull, os.O_RDONLY)

    async def render(_: int, __: int) -> RenderedPage:
        return RenderedPage(b"\x89PNG", 100, 100, 0, 0)

    pipeline = IngestionPipeline(
        create_session_factory(engine),
        FixtureParser(script),
        open_input,
        render,
        PipelineLimits(backoff_s=0.01),
    )
    return await pipeline.run_once("test-worker")


def code(r: httpx.Response) -> str:
    return str(r.json()["error"]["code"])


# ---------------------------------------------------------------- the normal way -------


async def test_process_then_read_pages(
    world: World,  # noqa: F811
    worker_engine: AsyncEngine,  # noqa: F811
) -> None:
    doc = await add(world)
    before = (await call(world.viewer, doc, "/processing")).json()
    assert before["status"] == "not_started" and before["pages_total"] == 3
    assert code(await call(world.viewer, doc, "/pages")) == "not_processed"

    r = await call(world.editor, doc, "/process", "POST")
    assert r.status_code == 202 and r.json()["status"] == "queued"
    assert (await call(world.viewer, doc, "")).json()["status"] == "queued"
    again = await call(world.owner, doc, "/process", "POST")
    assert again.status_code == 202 and again.json()["requested_at"] == r.json()["requested_at"]

    assert await extract(worker_engine, {2: ProviderPage("no idea", unreadable=True)})
    done = (await call(world.viewer, doc, "/processing")).json()
    assert (done["status"], done["pages_done"], done["pages_unreadable"]) == ("completed", 3, 1)
    assert done["error_code"] is None and done["next_attempt_at"] is None

    first = (await call(world.viewer, doc, "/pages", limit=2)).json()
    assert [p["page_number"] for p in first["items"]] == [1, 2] and first["next_after"] == 2
    rest = (await call(world.viewer, doc, "/pages", limit=2, after=2)).json()
    assert [p["page_number"] for p in rest["items"]] == [3] and rest["next_after"] is None

    page = (await call(world.viewer, doc, "/pages/1")).json()
    assert [e["kind"] for e in page["elements"]] == ["heading", "paragraph", "paragraph", "table"]
    assert page["elements"][3]["data"]["rows"] == [["A", "1"]]
    assert (await call(world.viewer, doc, "/pages/2")).json()["elements"] == []
    assert (await call(world.viewer, doc, "/pages/4")).status_code == 404


async def test_reprocessing_needs_force_and_keeps_old_pages_meanwhile(
    world: World,  # noqa: F811
    worker_engine: AsyncEngine,  # noqa: F811
) -> None:
    doc = await add(world, pages=1)
    await call(world.editor, doc, "/process", "POST")
    await extract(worker_engine)
    r = await call(world.editor, doc, "/process", "POST")
    assert r.status_code == 409 and code(r) == "already_processed"

    assert (await call(world.editor, doc, "/process", "POST", force=True)).status_code == 202
    old = (await call(world.viewer, doc, "/pages/1")).json()
    await extract(worker_engine, {1: ParsingError("page_refused", retryable=False)})
    assert (await call(world.viewer, doc, "/processing")).json()["error_code"] == "page_refused"
    assert (await call(world.viewer, doc, "/pages/1")).json() == old  # a failure loses nothing

    assert (await call(world.editor, doc, "/process", "POST")).status_code == 202
    await extract(worker_engine, {1: ProviderPage("<p>new</p>")})
    new = (await call(world.viewer, doc, "/pages/1")).json()
    assert [e["text"] for e in new["elements"]] == ["new"]


async def test_cancel(
    world: World,  # noqa: F811
    worker_engine: AsyncEngine,  # noqa: F811
) -> None:
    doc = await add(world)
    r = await call(world.editor, doc, "/processing/cancel", "POST")
    assert r.status_code == 409 and code(r) == "nothing_to_cancel"
    await call(world.editor, doc, "/process", "POST")
    r = await call(world.editor, doc, "/processing/cancel", "POST")
    assert r.status_code == 202 and r.json()["status"] == "cancelled"
    assert await extract(worker_engine) is False
    assert (await call(world.viewer, doc, "")).json()["status"] == "uploaded"


async def test_waiting_for_a_retry_is_visible(
    world: World,  # noqa: F811
    worker_engine: AsyncEngine,  # noqa: F811
) -> None:
    doc = await add(world, pages=2)
    await call(world.editor, doc, "/process", "POST")
    await extract(worker_engine, {2: ParsingError("provider_busy", retryable=True)})
    s = (await call(world.viewer, doc, "/processing")).json()
    assert (s["status"], s["attempt"], s["error_code"]) == ("queued", 1, "provider_busy")
    assert (s["pages_done"], s["pages_failed"]) == (1, 1) and s["next_attempt_at"]


# ---------------------------------------------------------------- authorization --------


@pytest.mark.parametrize(("method", "path", "write"), ROUTES)
async def test_roles_and_tenants(
    world: World,  # noqa: F811
    worker_engine: AsyncEngine,  # noqa: F811
    migrator_engine: AsyncEngine,
    method: str,
    path: str,
    write: bool,
) -> None:
    doc = await add(world)
    await call(world.editor, doc, "/process", "POST")
    await extract(worker_engine)
    jobs = "SELECT count(*) FROM processing_jobs"
    assert await scalar(migrator_engine, jobs) == 1

    anonymous = await world.api.client().request(method, f"/api/v1/documents/{doc}{path}")
    assert anonymous.status_code == 401
    foreign = await call(world.outsider, doc, path, method)
    missing = await call(world.outsider, str(uuid.uuid4()), path, method)
    assert foreign.status_code == missing.status_code == 404
    assert code(foreign) == code(missing) == "not_found"
    viewer = await call(world.viewer, doc, path, method)
    assert viewer.status_code == (403 if write else 200)
    assert await scalar(migrator_engine, jobs) == 1

    await world.owner.client.delete(f"/api/v1/documents/{doc}", headers=world.owner.auth)
    assert (await call(world.owner, doc, path, method)).status_code == 404


async def test_client_cannot_set_job_fields(world: World, migrator_engine: AsyncEngine) -> None:  # noqa: F811
    doc = await add(world)
    r = await world.editor.client.post(
        f"/api/v1/documents/{doc}/process",
        headers=world.editor.auth,
        json={"status": "completed", "max_attempts": 99, "requested_by": world.owner.id},
    )
    assert r.status_code == 202
    row = "SELECT status || max_attempts || (requested_by = :u) FROM processing_jobs"
    assert await scalar(migrator_engine, row, u=uuid.UUID(world.editor.id)) == "queued4true"


@pytest.mark.parametrize(
    ("path", "params"),
    [("/pages", {"limit": 51}), ("/pages", {"after": -1}), ("/pages/0", {}), ("/pages/x", {})],
)
async def test_bad_input_is_refused(world: World, path: str, params: dict[str, int]) -> None:  # noqa: F811
    assert (await call(world.viewer, str(uuid.uuid4()), path, **params)).status_code == 422


# ---------------------------------------------------------------- limits ---------------


async def test_user_limit_holds_under_parallel_requests(
    api_factory: ApiFactory, migrator_engine: AsyncEngine
) -> None:
    w = await _world(await api_factory(process_max_per_hour=3))
    docs = [await add(w, 1, salt=bytes([i])) for i in range(8)]
    replies = await asyncio.gather(*(call(w.editor, d, "/process", "POST") for d in docs))
    assert sorted(r.status_code for r in replies) == [202] * 3 + [429] * 5
    refused = next(r for r in replies if r.status_code == 429)
    assert 0 < int(refused.headers["retry-after"]) <= 3600
    assert await scalar(migrator_engine, "SELECT count(*) FROM processing_jobs") == 3
    throttled = "SELECT count(*) FROM document_events WHERE kind = 'process_throttled'"
    assert await scalar(migrator_engine, throttled) == 5
    # A repeated request for an active job costs nothing and still works.
    active = docs[[r.status_code for r in replies].index(202)]
    assert (await call(w.editor, active, "/process", "POST")).status_code == 202
    assert (await call(w.owner, docs[0], "/processing")).status_code == 200


async def test_user_limit_is_shared_by_all_their_workspaces(
    api_factory: ApiFactory, migrator_engine: AsyncEngine
) -> None:
    w = await _world(await api_factory(process_max_per_hour=2))
    docs = [await add(w, 1, salt=bytes([i])) for i in range(4)]
    for i in range(4):
        r = await upload(w.editor, w.editor.workspace_id, fx.valid_pdf(1, salt=bytes([i])))
        docs.insert(0, r.json()["id"])
    replies = await asyncio.gather(*(call(w.editor, d, "/process", "POST") for d in docs[::-1]))
    assert [r.status_code for r in replies].count(202) == 2


async def test_workspace_page_budget_counts_cancelled_and_deleted_documents(
    api_factory: ApiFactory,
) -> None:
    w = await _world(await api_factory(process_max_pages_per_day=5))
    a, b, c = [await add(w, 2, salt=bytes([i])) for i in range(3)]
    await call(w.editor, a, "/process", "POST")
    await call(w.editor, a, "/processing/cancel", "POST")
    await call(w.owner, b, "/process", "POST")
    await w.owner.client.delete(f"/api/v1/documents/{b}", headers=w.owner.auth)
    r = await call(w.owner, c, "/process", "POST")  # another user, same workspace
    assert r.status_code == 429 and int(r.headers["retry-after"]) > 3600


async def test_parallel_requests_for_one_document_make_one_job(
    world: World,  # noqa: F811
    migrator_engine: AsyncEngine,
) -> None:
    doc = await add(world)
    replies = await asyncio.gather(
        *(call(u, doc, "/process", "POST") for u in [world.editor, world.owner] * 4)
    )
    assert {r.status_code for r in replies} == {202}
    assert await scalar(migrator_engine, "SELECT count(*) FROM processing_jobs") == 1


# ---------------------------------------------------------------- leakage --------------


async def test_nothing_internal_is_returned_and_no_content_is_logged(
    world: World,  # noqa: F811
    worker_engine: AsyncEngine,  # noqa: F811
    migrator_engine: AsyncEngine,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    doc = await add(world, pages=1)
    replies = [await call(world.editor, doc, "/process", "POST")]
    await extract(worker_engine, {1: ProviderPage(f"<p>{CANARY}</p>")})
    replies += [await call(world.viewer, doc, p) for p in ("/processing", "/pages", "/pages/1")]
    assert CANARY in replies[-1].json()["elements"][0]["text"]
    sent = json.dumps([r.json() for r in replies])
    key = await scalar(migrator_engine, "SELECT storage_key FROM documents")
    for secret in (key, "test-worker", "fixture", "lease", "job_id", "page-html"):
        assert secret not in sent, secret
    formatter = JsonFormatter()
    logged = "\n".join(formatter.format(r) for r in caplog.records if "sqlalchemy" not in r.name)
    assert "processing_requested" in logged
    assert CANARY not in logged and key not in logged
    kinds = "SELECT count(*) FROM document_events WHERE kind = 'process_requested'"
    assert await scalar(migrator_engine, kinds) == 1
