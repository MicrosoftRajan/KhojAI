"""The ingestion pipeline and the storage broker against real Postgres, as their real roles.
Rendering and parsing are faked here; tests/sandbox runs the real containers."""

from __future__ import annotations

import asyncio
import logging
import os
import secrets
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.db.models import ElementKind
from app.db.repositories import processing as processing_repo
from app.db.repositories.processing import ElementData, LeaseLostError
from app.db.session import create_session_factory
from app.services.documents.rendering import PageRenderError, RenderedPage
from app.services.leases import keep_lease
from app.services.parsing.base import NormalisedPage, OutputFormat, ParserSpec, ParsingError
from app.services.parsing.base import ProviderPage as Raw
from app.services.processing import pipeline as pipeline_module
from app.services.processing.pipeline import IngestionPipeline, PipelineLimits
from app.services.storage.broker_client import InputUnavailableError
from app.services.storage.local import LocalStorageBackend
from app.workers.broker import Broker
from app.workers.settings import BrokerSettings
from tests.integration.test_processing import (  # noqa: F401 - fixtures
    Env,
    app_engine,
    broker_engine,
    env,
    worker_engine,
)

pytestmark = pytest.mark.integration

PNG = b"\x89PNG"
CANARY = "canary-7f3a-गोपनीय"


def rendered(fonts: int = 0, images: int = 0) -> RenderedPage:
    return RenderedPage(PNG, 1700, 2200, fonts, images)


class Fake:
    """Input, renderer and parser in one. A page's script is a list: one entry per call, the
    last one repeated. Entries are results, exceptions, or async functions giving a result."""

    spec = ParserSpec("fixture", "rev-1")

    def __init__(self) -> None:
        self.renders: dict[int, Any] = {}
        self.parses: dict[int, list[Any]] = {}
        self.input_error: InputUnavailableError | None = None
        self.calls: list[tuple[str, int]] = []
        self.fds: list[int] = []

    async def open_input(self, token: str) -> int:
        if self.input_error:
            raise self.input_error
        self.fds.append(os.open(os.devnull, os.O_RDONLY))
        return self.fds[-1]

    async def render(self, fd: int, number: int) -> RenderedPage:
        os.fstat(fd)  # fails if the descriptor was closed too early
        self.calls.append(("render", number))
        result = self.renders.get(number, rendered())
        if isinstance(result, Exception):
            raise result
        return result  # type: ignore[no-any-return]

    async def parse_page(self, png: bytes, number: int) -> Raw:
        assert png == PNG
        self.calls.append(("parse", number))
        script = self.parses.get(number) or [Raw(f"<h1>Page {number}</h1><p>{CANARY}</p>")]
        step = script.pop(0) if len(script) > 1 else script[0]
        if isinstance(step, Exception):
            raise step
        return await step() if callable(step) else step  # type: ignore[no-any-return]

    async def aclose(self) -> None: ...

    def closed(self) -> bool:
        for fd in self.fds:
            try:
                os.fstat(fd)
            except OSError:
                continue
            return False
        return True


@pytest.fixture
def fake() -> Fake:
    return Fake()


Make = Callable[..., IngestionPipeline]


@pytest.fixture
def make(env: Env, fake: Fake) -> Make:  # noqa: F811
    def _make(**limits: Any) -> IngestionPipeline:
        settings = PipelineLimits(**{"lease_s": 30, "backoff_s": 0.01, **limits})
        sessions = create_session_factory(env.worker)
        return IngestionPipeline(sessions, fake, fake.open_input, fake.render, settings)

    return _make


async def pages(env: Env) -> list[tuple[Any, ...]]:  # noqa: F811
    async with env.admin.begin() as conn:
        rows = await conn.execute(
            text(
                "SELECT page_number, status, error_code, warnings FROM document_pages "
                "ORDER BY page_number"
            )
        )
        return [(r[0], r[1], r[2], list(r[3])) for r in rows]


async def job(env: Env) -> tuple[Any, ...]:  # noqa: F811
    async with env.admin.begin() as conn:
        row = await conn.execute(text("SELECT status, attempts, error_code FROM processing_jobs"))
        return tuple(row.one())


async def due_now(env: Env) -> None:  # noqa: F811
    await env.sql("UPDATE processing_jobs SET run_after = now() - interval '1 s'")


# ---------------------------------------------------------------- results --------------


async def test_document_is_extracted(
    env: Env,  # noqa: F811
    fake: Fake,
    make: Make,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG, logger="patramiq")
    await env.enqueue(env.a)
    assert await make().run_once("w1") is True
    assert await env.statuses(env.a) == ("completed", "completed")
    assert await pages(env) == [(1, "completed", None, []), (2, "completed", None, [])]
    stored = await env.sql("SELECT string_agg(text, '|' ORDER BY position) FROM document_elements")
    assert stored.count(CANARY) == 2
    attempt = "SELECT provider || model_revision || pipeline_version FROM processing_attempts"
    assert await env.sql(attempt) == "fixturerev-1page-html-v1"
    assert fake.closed()
    assert await make().run_once("w1") is False  # nothing left
    assert caplog.records and CANARY not in caplog.text


async def test_problems_are_recorded_as_warnings(env: Env, fake: Fake, make: Make) -> None:  # noqa: F811
    wide = "<table><tr>" + "<td>x</td>" * 101 + "</tr></table>"
    fake.renders = {1: rendered(fonts=2, images=1), 2: rendered(images=1)}
    fake.parses = {1: [Raw(wide)], 2: [Raw("")]}
    await env.enqueue(env.a)
    await make().run_once("w1")
    assert await pages(env) == [
        (1, "completed", None, ["substituted_fonts", "unreadable_images", "tables_as_text"]),
        # Nothing was read and its scan is broken: not a blank page.
        (2, "unreadable", None, ["unreadable_images"]),
    ]
    assert await env.statuses(env.a) == ("completed", "completed")


async def test_blank_and_unreadable_pages_are_results(env: Env, fake: Fake, make: Make) -> None:  # noqa: F811
    fake.parses = {1: [Raw("", OutputFormat.TEXT)], 2: [Raw("I don't know", unreadable=True)]}
    await env.enqueue(env.a)
    await make().run_once("w1")
    assert [p[1] for p in await pages(env)] == ["completed", "unreadable"]
    assert await env.sql("SELECT count(*) FROM document_elements") == 0


# ---------------------------------------------------------------- failures -------------

BUSY = ParsingError("provider_busy", retryable=True)
CUT = Raw("<p>cut", complete=False)


async def test_page_is_retried_within_the_attempt(env: Env, fake: Fake, make: Make) -> None:  # noqa: F811
    fake.parses = {1: [BUSY, CUT, Raw("<p>third time</p>")]}
    await env.enqueue(env.a)
    await make().run_once("w1")
    assert await env.statuses(env.a) == ("completed", "completed")
    assert fake.calls.count(("parse", 1)) == 3
    assert fake.calls.count(("render", 1)) == 1


async def test_next_attempt_does_only_the_failed_page(env: Env, fake: Fake, make: Make) -> None:  # noqa: F811
    fake.parses = {2: [CUT]}
    await env.enqueue(env.a)
    await make().run_once("w1")
    assert await job(env) == ("queued", 1, "output_truncated")
    assert [p[1:3] for p in await pages(env)] == [
        ("completed", None),
        ("failed", "output_truncated"),
    ]
    assert await make().run_once("w1") is False  # backing off

    fake.parses, fake.calls = {}, []
    await due_now(env)
    await make().run_once("w2")
    assert fake.calls == [("render", 2), ("parse", 2)]
    assert await job(env) == ("completed", 2, None)


async def test_permanent_page_failure_fails_the_job_but_keeps_good_pages(
    env: Env,  # noqa: F811
    fake: Fake,
    make: Make,
) -> None:
    fake.renders = {1: PageRenderError("render_failed", retryable=False)}
    fake.parses = {2: [CUT]}  # retryable, but page 1 can never work
    await env.enqueue(env.a, await env.add_document(env.a, pages=3))
    await make().run_once("w1")
    assert await job(env) == ("failed", 1, "render_failed")
    assert [p[1] for p in await pages(env)] == ["failed", "failed", "completed"]


async def test_content_the_database_rejects_fails_only_its_page(
    env: Env,  # noqa: F811
    make: Make,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bad = NormalisedPage([ElementData(ElementKind.HEADING, CANARY)])  # a heading needs a level
    real = pipeline_module.normalise_page
    monkeypatch.setattr(
        pipeline_module,
        "normalise_page",
        lambda raw: bad if "Page 1<" in raw.content else real(raw),
    )
    await env.enqueue(env.a)
    await make().run_once("w1")
    assert await job(env) == ("failed", 1, "content_rejected")
    assert [p[1] for p in await pages(env)] == ["failed", "completed"]


@pytest.mark.parametrize("where", ["renderer", "provider", "input"])
async def test_outage_stops_the_attempt_at_once(
    env: Env,  # noqa: F811
    fake: Fake,
    make: Make,
    where: str,
) -> None:
    if where == "renderer":
        fake.renders = {1: PageRenderError("renderer_unavailable", retryable=True)}
    elif where == "provider":
        fake.parses = {1: [ParsingError("provider_down", retryable=True, unavailable=True)]}
    else:
        fake.input_error = InputUnavailableError("storage_unavailable", retryable=True)
    await env.enqueue(env.a, await env.add_document(env.a, pages=50))
    await make(page_concurrency=1).run_once("w1")
    assert (await job(env))[:2] == ("queued", 1)
    assert {n for _, n in fake.calls} <= {1}  # the other 49 pages were not tried
    assert await pages(env) == []
    assert fake.closed()


async def test_missing_file_is_permanent(env: Env, fake: Fake, make: Make) -> None:  # noqa: F811
    fake.input_error = InputUnavailableError("input_missing", retryable=False)
    await env.enqueue(env.a)
    await make().run_once("w1")
    assert await job(env) == ("failed", 1, "input_missing")


async def test_bug_in_one_job_is_contained(
    env: Env,  # noqa: F811
    fake: Fake,
    make: Make,
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake.parses = {1: [KeyError("surprise")]}
    await env.enqueue(env.a)
    assert await make().run_once("w1") is True
    assert await job(env) == ("queued", 1, "internal_error")


async def test_slow_provider_times_out(env: Env, fake: Fake, make: Make) -> None:  # noqa: F811
    async def forever() -> Raw:
        await asyncio.sleep(60)
        raise AssertionError

    fake.parses = {1: [forever]}
    await env.enqueue(env.a)
    start = time.monotonic()
    await make(parse_timeout_s=0.2, page_tries=2).run_once("w1")
    assert await job(env) == ("queued", 1, "provider_timeout")
    assert time.monotonic() - start < 10


async def test_stop_hands_the_job_back_with_finished_pages(
    env: Env,  # noqa: F811
    fake: Fake,
    make: Make,
) -> None:
    stop = asyncio.Event()

    async def finish_while_stopping() -> Raw:
        stop.set()
        return Raw("<p>one</p>")

    fake.parses = {1: [finish_while_stopping]}
    await env.enqueue(env.a, await env.add_document(env.a, pages=20))
    await make(page_concurrency=1).run_once("w1", stop)
    assert await job(env) == ("queued", 1, "worker_stopped")
    assert await pages(env) == [(1, "completed", None, [])]


# ---------------------------------------------------------------- lease ----------------


@pytest.mark.parametrize("cause", ["takeover", "cancel", "delete"])
async def test_nothing_is_written_after_losing_the_lease(
    env: Env,  # noqa: F811
    fake: Fake,
    make: Make,
    cause: str,
) -> None:
    async def lose_then_answer() -> Raw:
        if cause == "cancel":
            await env.cancel(env.a)
        elif cause == "delete":
            await env.sql(
                "UPDATE documents SET status = 'deleting', deleted_at = now() WHERE id = :d",
                d=env.a.doc,
            )
        else:
            await env.sql("UPDATE processing_jobs SET lease_expires_at = now() - interval '1 s'")
            await env.must_claim("thief")
        return Raw("<p>too late</p>")

    fake.parses = {1: [lose_then_answer]}
    await env.enqueue(env.a)
    assert await make(page_concurrency=1).run_once("w1") is True
    assert await pages(env) == []
    assert ("render", 2) not in fake.calls  # work stopped, not only writes
    expected = "processing" if cause == "takeover" else "cancelled"
    assert (await job(env))[0] == expected  # the new owner's job is untouched
    assert fake.closed()


async def test_lost_lease_interrupts_a_waiting_worker(env: Env, fake: Fake, make: Make) -> None:  # noqa: F811
    """The heartbeat notices, even while the provider hangs."""

    async def cancel_then_hang() -> Raw:
        await env.cancel(env.a)
        await asyncio.sleep(60)
        raise AssertionError

    fake.parses = {1: [cancel_then_hang]}
    await env.enqueue(env.a)
    start = time.monotonic()
    await make().run_once("w1")
    assert time.monotonic() - start < 15  # lease 30 s, renewed every 7.5 s
    assert await pages(env) == [] or [p[0] for p in await pages(env)] == [2]
    assert fake.closed()


async def test_unreachable_database_counts_as_a_lost_lease() -> None:
    def broken() -> Any:
        raise OSError("no route")

    start = time.monotonic()
    with pytest.raises(LeaseLostError):
        async with asyncio.timeout(10):
            await keep_lease(broken, processing_repo.heartbeat, "t", 1, start)  # type: ignore[arg-type]
    assert 0.9 < time.monotonic() - start < 2


async def test_parallel_workers_process_every_document_once(
    env: Env,  # noqa: F811
    fake: Fake,
    make: Make,
) -> None:
    for _ in range(6):
        await env.enqueue(env.a, await env.add_document(env.a, pages=3))

    async def drain(name: str) -> int:
        count = 0
        while await make().run_once(name):
            count += 1
        return count

    done = await asyncio.gather(*(drain(f"w{i}") for i in range(3)))
    assert sum(done) == 6
    assert await env.sql("SELECT count(*) FROM processing_jobs WHERE status = 'completed'") == 6
    assert await env.sql("SELECT count(*) FROM document_pages") == 18
    assert len(fake.calls) == 36  # 18 renders + 18 parses: no page was paid for twice


# ---------------------------------------------------------------- broker ---------------


@pytest.fixture
async def broker(broker_engine: AsyncEngine, tmp_path: Path) -> AsyncIterator[Broker]:  # noqa: F811
    settings = BrokerSettings(storage_local_root=tmp_path / "store")
    yield Broker(settings, broker_engine)


async def _store(env: Env, root: Path, data: bytes) -> str:  # noqa: F811
    import hashlib

    key: str = await env.sql("SELECT storage_key FROM documents WHERE id = :d", d=env.a.doc)
    backend = LocalStorageBackend(root)
    staging = backend.open_staging()
    staging.write(data)
    backend.promote(staging, key)
    await env.sql(
        "UPDATE documents SET size_bytes = :n, sha256 = :h WHERE id = :d",
        n=len(data),
        h=hashlib.sha256(data).digest(),
        d=env.a.doc,
    )
    return key


async def test_broker_opens_only_the_leased_file(env: Env, broker: Broker, tmp_path: Path) -> None:  # noqa: F811
    data = b"%PDF-" + os.urandom(3_000_000)
    key = await _store(env, tmp_path / "store", data)
    await env.enqueue(env.a)
    leased, token = await env.must_claim()

    status, fd = await broker.resolve(token)
    assert status == "ok"
    with os.fdopen(fd, "rb") as f:
        assert f.read() == data  # from the start
        with pytest.raises(OSError):
            os.write(f.fileno(), b"x")
    assert await broker.resolve(secrets.token_urlsafe(32)) == ("no_lease", -1)

    path = tmp_path / "store" / key
    path.write_bytes(data[:-1] + b"!")
    assert await broker.resolve(token) == ("changed", -1)
    path.write_bytes(data[:-1])
    assert await broker.resolve(token) == ("changed", -1)
    path.unlink()
    path.symlink_to("/etc/passwd")
    assert await broker.resolve(token) == ("missing", -1)
    path.unlink()
    assert await broker.resolve(token) == ("missing", -1)

    await env.expire(leased.job_id)
    assert await broker.resolve(token) == ("no_lease", -1)


async def test_broker_leaks_no_descriptors(env: Env, broker: Broker, tmp_path: Path) -> None:  # noqa: F811
    key = await _store(env, tmp_path / "store", b"%PDF-x")
    await env.enqueue(env.a)
    _, token = await env.must_claim()
    await broker.resolve(token)  # warm up the connection pool
    folder = "/dev/fd"
    before = len(os.listdir(folder))
    for _ in range(20):
        status, fd = await broker.resolve(token)
        assert status == "ok"
        os.close(fd)
    (tmp_path / "store" / key).write_bytes(b"%PDF-y")
    for _ in range(20):
        assert (await broker.resolve(token))[0] == "changed"
    assert len(os.listdir(folder)) <= before + 1
