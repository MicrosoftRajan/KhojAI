"""Processing schema (migration 0005), against real Postgres as the real roles: state
machine, lease fencing, tenant isolation and least privilege. No worker process exists yet;
these tests act as one through the repository, and as an attacker through raw SQL."""

from __future__ import annotations

import asyncio
import hashlib
import secrets
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine

from app.db.migration_settings import MigrationSettings
from app.db.models import (
    Document,
    DocumentElement,
    DocumentPage,
    ElementKind,
    JobStatus,
    PageStatus,
    ProcessingJob,
)
from app.db.repositories import processing as repo
from app.db.repositories.processing import ElementData, LeaseLostError, PageData
from app.db.session import build_ssl_context, create_engine, create_session_factory
from app.db.tenancy import lease_transaction, tenant_transaction
from tests.integration.conftest import Api, _db_kwargs, make_it_settings

pytestmark = pytest.mark.integration

PAGES = 2


def _role_engine(role: str) -> AsyncEngine:
    """Connects as the migrator but runs as ``role`` from the first statement (the processing
    roles have no login yet). Privileges and RLS are those of ``role``."""
    s = MigrationSettings(**_db_kwargs())
    return create_async_engine(
        s.url(),
        connect_args={
            "ssl": build_ssl_context(s.db_ssl_mode, s.db_ssl_root_cert),
            "server_settings": {"role": role},
        },
    )


@pytest.fixture
async def app_engine(migrator_engine: AsyncEngine) -> AsyncIterator[AsyncEngine]:
    engine = create_engine(make_it_settings())
    yield engine
    await engine.dispose()


@pytest.fixture
async def worker_engine(migrator_engine: AsyncEngine) -> AsyncIterator[AsyncEngine]:
    engine = _role_engine("patramiq_worker")
    yield engine
    await engine.dispose()


@pytest.fixture
async def broker_engine(migrator_engine: AsyncEngine) -> AsyncIterator[AsyncEngine]:
    engine = _role_engine("patramiq_broker")
    yield engine
    await engine.dispose()


@dataclass
class Tenant:
    user: uuid.UUID
    ws: uuid.UUID
    doc: uuid.UUID


@dataclass
class Env:
    a: Tenant
    b: Tenant
    app: AsyncEngine
    worker: AsyncEngine
    admin: AsyncEngine

    async def sql(self, statement: str, **params: Any) -> Any:
        async with self.admin.begin() as conn:
            result = await conn.execute(text(statement), params)
            return result.scalar() if result.returns_rows else result.rowcount

    async def add_document(self, tenant: Tenant, pages: int = PAGES) -> uuid.UUID:
        doc = uuid.uuid4()
        await self.sql(
            "INSERT INTO documents (id, workspace_id, uploaded_by, display_name, storage_key, "
            "mime_type, size_bytes, sha256, page_count, status) VALUES (:id, :ws, :by, 'x.pdf', "
            ":key, 'application/pdf', 10, :sha, :pages, 'uploaded')",
            id=doc,
            ws=tenant.ws,
            by=tenant.user,
            key=f"{tenant.ws}/{secrets.token_urlsafe(24)}.pdf",
            sha=hashlib.sha256(doc.bytes).digest(),
            pages=pages,
        )
        return doc

    async def enqueue(self, tenant: Tenant, doc: uuid.UUID | None = None) -> tuple[uuid.UUID, bool]:
        async with (
            create_session_factory(self.app)() as session,
            tenant_transaction(session, tenant.user),
        ):
            document = (
                await session.execute(
                    select(Document).where(Document.id == (doc or tenant.doc)).with_for_update()
                )
            ).scalar_one()
            job, created = await repo.enqueue(session, document, tenant.user)
            return job.id, created

    async def cancel(self, tenant: Tenant, doc: uuid.UUID | None = None) -> uuid.UUID | None:
        async with (
            create_session_factory(self.app)() as session,
            tenant_transaction(session, tenant.user),
        ):
            return await repo.cancel(session, doc or tenant.doc)

    async def claim(self, name: str = "w1") -> tuple[repo.ClaimedJob | None, str]:
        token = secrets.token_urlsafe(32)
        async with create_session_factory(self.worker)() as session, session.begin():
            job = await repo.claim(
                session,
                worker_id=name,
                token=token,
                lease_s=60,
                provider="fixture",
                model_revision=None,
                pipeline_version="test",
            )
        return job, token

    async def must_claim(self, name: str = "w1") -> tuple[repo.ClaimedJob, str]:
        job, token = await self.claim(name)
        assert job is not None
        return job, token

    async def leased(self, token: str, call: Callable[[AsyncSession], Awaitable[Any]]) -> Any:
        async with (
            create_session_factory(self.worker)() as session,
            lease_transaction(session, token),
        ):
            return await call(session)

    async def save(self, token: str, job: repo.ClaimedJob, page: PageData) -> bool:
        return bool(await self.leased(token, lambda s: repo.save_page(s, job, page)))

    async def expire(self, job: uuid.UUID) -> None:
        await self.sql(
            "UPDATE processing_jobs SET lease_expires_at = now() - interval '1 s' WHERE id = :j",
            j=job,
        )

    async def statuses(self, tenant: Tenant) -> tuple[str, str]:
        return (
            await self.sql(
                "SELECT status FROM processing_jobs WHERE document_id = :d "
                "ORDER BY created_at DESC LIMIT 1",
                d=tenant.doc,
            ),
            await self.sql("SELECT status FROM documents WHERE id = :d", d=tenant.doc),
        )


@pytest.fixture
async def env(
    api: Api, app_engine: AsyncEngine, worker_engine: AsyncEngine, migrator_engine: AsyncEngine
) -> Env:
    tenants = []
    for name in ("a", "b"):
        r = await api.register(f"proc.{name}@example.com")
        tenants.append(
            Tenant(uuid.UUID(r["user"]["id"]), uuid.UUID(r["workspace"]["id"]), uuid.uuid4())
        )
    e = Env(tenants[0], tenants[1], app_engine, worker_engine, migrator_engine)
    for t in tenants:
        t.doc = await e.add_document(t)
    return e


def page(number: int, content: str = "नमस्ते, hello") -> PageData:
    return PageData(
        page_number=number,
        status=PageStatus.COMPLETED,
        elements=(
            ElementData(ElementKind.HEADING, content, heading_level=1),
            ElementData(
                ElementKind.TABLE,
                data={"rows": [[{"text": "राशि"}, {"text": "₹ 1,000", "colspan": 2}]]},
            ),
        ),
        image_width=1700,
        image_height=2200,
        output_tokens=42,
    )


FAILED_PAGE = PageData(1, PageStatus.FAILED, error_code="provider_timeout")


# ---------------------------------------------------------------- lifecycle -----------


async def test_full_lifecycle_preserves_structure_and_order(env: Env) -> None:
    job_id, created = await env.enqueue(env.a)
    assert created and await env.statuses(env.a) == ("queued", "queued")
    job, token = await env.must_claim()
    assert (job.job_id, job.document_id, job.attempt, job.page_count) == (
        job_id,
        env.a.doc,
        1,
        PAGES,
    )
    assert await env.statuses(env.a) == ("processing", "processing")
    for n in (2, 1):
        assert await env.save(token, job, page(n))
    assert await env.leased(token, lambda s: repo.finish(s, "completed")) is JobStatus.COMPLETED
    assert await env.statuses(env.a) == ("completed", "completed")

    async with (
        create_session_factory(env.app)() as session,
        tenant_transaction(session, env.a.user),
    ):
        pages = (
            (await session.execute(select(DocumentPage).order_by(DocumentPage.page_number)))
            .scalars()
            .all()
        )
        assert [p.page_number for p in pages] == [1, 2]
        elements = (
            (
                await session.execute(
                    select(DocumentElement)
                    .where(DocumentElement.page_id == pages[0].id)
                    .order_by(DocumentElement.position)
                )
            )
            .scalars()
            .all()
        )
        assert [e.kind for e in elements] == ["heading", "table"]
        assert elements[0].text == "नमस्ते, hello"
        assert elements[1].data == page(1).elements[1].data
        assert elements[0].bbox is None and elements[0].confidence is None
    # Absent data is SQL NULL, not a JSON null.
    assert await env.sql("SELECT count(*) FROM document_elements WHERE data IS NULL") == PAGES
    # Nothing left to do, and the finished lease is useless.
    assert (await env.claim())[0] is None
    with pytest.raises(LeaseLostError):
        await env.leased(token, lambda s: repo.heartbeat(s, 60))


async def test_completion_requires_every_page(env: Env) -> None:
    await env.enqueue(env.a)
    job, token = await env.must_claim()
    await env.save(token, job, page(2))
    await env.save(token, job, FAILED_PAGE)
    with pytest.raises(DBAPIError, match="missing pages"):
        await env.leased(token, lambda s: repo.finish(s, "completed"))
    assert await env.statuses(env.a) == ("processing", "processing")


async def test_unreadable_page_is_a_result_not_a_failure(env: Env) -> None:
    await env.enqueue(env.a)
    job, token = await env.must_claim()
    await env.save(token, job, page(1))
    await env.save(token, job, PageData(2, PageStatus.UNREADABLE))
    assert await env.leased(token, lambda s: repo.finish(s, "completed")) is JobStatus.COMPLETED


async def test_retry_backs_off_resumes_and_replaces_only_failed_pages(env: Env) -> None:
    await env.enqueue(env.a)
    job, token = await env.must_claim()
    await env.save(token, job, FAILED_PAGE)
    await env.save(token, job, page(2))
    status = await env.leased(token, lambda s: repo.finish(s, "retry", "provider_timeout"))
    assert status is JobStatus.QUEUED and await env.statuses(env.a) == ("queued", "queued")
    delay = await env.sql("SELECT extract(epoch FROM run_after - now()) FROM processing_jobs")
    assert 40 < delay <= 73
    assert (await env.claim())[0] is None  # not due yet
    await env.sql("UPDATE processing_jobs SET run_after = now()")
    again, token = await env.must_claim("w2")
    assert (again.job_id, again.attempt) == (job.job_id, 2)
    assert await env.leased(token, lambda s: repo.finished_pages(s, again)) == {2}
    assert await env.save(token, again, page(1))  # replaces the failed page
    assert not await env.save(token, again, page(2, "overwritten"))  # finished: immutable
    assert await env.sql("SELECT count(*) FROM document_elements WHERE text = 'overwritten'") == 0
    assert await env.leased(token, lambda s: repo.finish(s, "completed")) is JobStatus.COMPLETED


async def test_retries_are_bounded(env: Env) -> None:
    await env.enqueue(env.a)
    for attempt in range(1, 5):
        await env.sql("UPDATE processing_jobs SET run_after = now()")
        job, token = await env.must_claim()
        assert job.attempt == attempt
        status = await env.leased(token, lambda s: repo.finish(s, "retry", "provider_timeout"))
    assert status is JobStatus.FAILED and await env.statuses(env.a) == ("failed", "failed")
    assert (await env.claim())[0] is None
    assert await env.sql("SELECT count(*) FROM processing_attempts WHERE finished_at > now()") == 0
    _, created = await env.enqueue(env.a)  # an editor may ask again
    assert created


async def test_new_extraction_replaces_the_old_one_only_when_complete(env: Env) -> None:
    for content in ("first", "second"):
        await env.enqueue(env.a)
        job, token = await env.must_claim()
        await env.save(token, job, page(1, content))
        if content == "second":
            count = "SELECT count(*) FROM document_elements WHERE text = 'first'"
            assert await env.sql(count) == 2  # still served while the new run is unfinished
        await env.save(token, job, page(2, content))
        await env.leased(token, lambda s: repo.finish(s, "completed"))
    assert await env.sql("SELECT count(*) FROM document_pages") == PAGES
    assert await env.sql("SELECT count(*) FROM document_elements WHERE text = 'first'") == 0


# ---------------------------------------------------------------- concurrency ---------


async def test_concurrent_requests_create_one_job(env: Env) -> None:
    results = await asyncio.gather(*(env.enqueue(env.a) for _ in range(5)))
    assert len({job for job, _ in results}) == 1
    assert sum(created for _, created in results) == 1


async def test_active_job_uniqueness_is_enforced_by_the_database(env: Env) -> None:
    await env.enqueue(env.a)
    with pytest.raises(IntegrityError, match="uq_processing_jobs_document_id_active"):
        await env.sql(
            "INSERT INTO processing_jobs (id, document_id, workspace_id, requested_by) "
            "VALUES (gen_random_uuid(), :d, :w, :u)",
            d=env.a.doc,
            w=env.a.ws,
            u=env.a.user,
        )


async def test_racing_workers_never_share_a_job(env: Env) -> None:
    docs = [env.a.doc] + [await env.add_document(env.a) for _ in range(2)]
    for doc in docs:
        await env.enqueue(env.a, doc)
    claims = await asyncio.gather(*(env.claim(f"w{i}") for i in range(5)))
    claimed = [job.document_id for job, _ in claims if job]
    assert len(claimed) == len(set(claimed))
    while (job := (await env.claim("late"))[0]) is not None:  # skipped, never lost
        claimed.append(job.document_id)
    assert sorted(claimed) == sorted(docs)


async def test_takeover_waits_for_an_uncommitted_page(env: Env) -> None:
    """A write that passed the lease check commits before anyone can take the job away."""
    await env.enqueue(env.a)
    job, token = await env.must_claim()
    async with (
        create_session_factory(env.worker)() as session,
        lease_transaction(session, token),
    ):
        await repo.save_page(session, job, page(1))
        cancelling = asyncio.create_task(env.cancel(env.a))
        await asyncio.sleep(0.5)
        assert not cancelling.done()
        assert (await env.claim("w2"))[0] is None
    assert await cancelling == job.job_id
    with pytest.raises(LeaseLostError):
        await env.save(token, job, page(2))


# ---------------------------------------------------------------- lease fencing -------


async def _expired(env: Env, job: repo.ClaimedJob) -> None:
    await env.expire(job.job_id)


async def _taken_over(env: Env, job: repo.ClaimedJob) -> None:
    await env.expire(job.job_id)
    other, _ = await env.must_claim("w2")
    assert other.job_id == job.job_id and other.attempt == 2


async def _cancelled(env: Env, job: repo.ClaimedJob) -> None:
    assert await env.cancel(env.a) == job.job_id
    assert await env.statuses(env.a) == ("cancelled", "uploaded")


async def _deleted(env: Env, job: repo.ClaimedJob) -> None:
    await env.sql(
        "UPDATE documents SET status = 'deleting', deleted_at = now() WHERE id = :d", d=env.a.doc
    )


@pytest.mark.parametrize("lose", [_expired, _taken_over, _cancelled, _deleted])
async def test_every_write_fails_closed_after_losing_the_lease(
    env: Env, lose: Callable[[Env, repo.ClaimedJob], Awaitable[None]]
) -> None:
    await env.enqueue(env.a)
    job, token = await env.must_claim()
    await env.save(token, job, FAILED_PAGE)
    await lose(env, job)
    before = await env.sql("SELECT count(*) FROM document_pages")
    for call in (
        lambda s: repo.save_page(s, job, page(2)),
        lambda s: repo.save_page(s, job, page(1)),
        lambda s: repo.heartbeat(s, 60),
        lambda s: repo.finish(s, "completed"),
        lambda s: repo.finish(s, "retry", "x"),
        lambda s: repo.finish(s, "failed", "x"),
    ):
        with pytest.raises(LeaseLostError):
            await env.leased(token, call)
    assert await env.leased(token, lambda s: repo.finished_pages(s, job)) == set()  # nor reads
    assert await env.sql("SELECT count(*) FROM document_pages") == before


async def test_heartbeat_extends_until_the_attempt_time_limit(env: Env) -> None:
    await env.enqueue(env.a)
    _, token = await env.must_claim()
    await env.leased(token, lambda s: repo.heartbeat(s, 600))
    left = await env.sql("SELECT extract(epoch FROM lease_expires_at - now()) FROM processing_jobs")
    assert 590 < left <= 600
    await env.sql("UPDATE processing_jobs SET started_at = now() - interval '3 hours'")
    with pytest.raises(LeaseLostError):
        await env.leased(token, lambda s: repo.heartbeat(s, 60))


async def test_crash_on_last_attempt_fails_the_job(env: Env) -> None:
    await env.enqueue(env.a)
    await env.sql("UPDATE processing_jobs SET attempts = 3")
    job, _ = await env.must_claim()
    assert job.attempt == 4
    await env.expire(job.job_id)
    assert (await env.claim("w2"))[0] is None
    assert await env.statuses(env.a) == ("failed", "failed")
    assert await env.sql("SELECT error_code FROM processing_jobs") == "worker_lost"
    assert await env.sql("SELECT outcome FROM processing_attempts") == "lease_expired"


# ---------------------------------------------------------------- deletion, cancel ----


async def test_deleting_a_document_stops_work_and_removes_content(env: Env) -> None:
    await env.enqueue(env.a)
    job, token = await env.must_claim()
    await env.save(token, job, page(1))
    async with env.app.begin() as conn:  # as the API does it: app role, ordinary UPDATE
        await conn.execute(
            text("SELECT set_config('app.user_id', :u, true)"), {"u": str(env.a.user)}
        )
        await conn.execute(
            text("UPDATE documents SET status = 'deleting', deleted_at = now() WHERE id = :d"),
            {"d": env.a.doc},
        )
    assert await env.sql("SELECT count(*) FROM document_pages") == 0
    assert await env.sql("SELECT count(*) FROM document_elements") == 0
    assert await env.sql("SELECT status FROM processing_jobs") == "cancelled"
    assert await env.sql("SELECT error_code FROM processing_attempts") == "document_deleted"


async def test_cancelled_reprocessing_keeps_the_finished_extraction(env: Env) -> None:
    await env.enqueue(env.a)
    job, token = await env.must_claim()
    for n in (1, 2):
        await env.save(token, job, page(n))
    await env.leased(token, lambda s: repo.finish(s, "completed"))
    await env.enqueue(env.a)
    assert await env.cancel(env.a) is not None
    assert await env.statuses(env.a) == ("cancelled", "completed")
    assert await env.sql("SELECT count(*) FROM document_pages") == PAGES
    assert await env.cancel(env.a) is None  # nothing active


async def test_only_editors_of_the_workspace_can_cancel(env: Env) -> None:
    await env.enqueue(env.a)
    assert await env.cancel(env.b, env.a.doc) is None
    await env.sql(
        "INSERT INTO workspace_members (workspace_id, user_id, role) VALUES (:w, :u, 'viewer')",
        w=env.a.ws,
        u=env.b.user,
    )
    assert await env.cancel(env.b, env.a.doc) is None
    assert await env.statuses(env.a) == ("queued", "queued")


# ---------------------------------------------------------------- tenant isolation ----

_TABLES = ("processing_jobs", "processing_attempts", "document_pages", "document_elements")


async def test_extracted_content_is_isolated_between_tenants(env: Env) -> None:
    await env.enqueue(env.a)
    job, token = await env.must_claim()
    await env.save(token, job, page(1))
    for user, expected in ((env.a.user, True), (env.b.user, False), (None, False)):
        async with env.app.begin() as conn:
            await conn.execute(
                text("SELECT set_config('app.user_id', :u, true)"), {"u": str(user or "")}
            )
            for table in _TABLES:
                count = (await conn.execute(text(f"SELECT count(id) FROM {table}"))).scalar_one()  # noqa: S608
                assert (count > 0) is expected, (table, user)


async def test_queueing_is_limited_to_own_live_documents_as_editor(env: Env) -> None:
    async def insert(user: uuid.UUID, doc: uuid.UUID, ws: uuid.UUID, by: uuid.UUID) -> None:
        async with env.app.begin() as conn:
            await conn.execute(text("SELECT set_config('app.user_id', :u, true)"), {"u": str(user)})
            await conn.execute(
                text(
                    "INSERT INTO processing_jobs (id, document_id, workspace_id, requested_by) "
                    "VALUES (gen_random_uuid(), :d, :w, :by)"
                ),
                {"d": doc, "w": ws, "by": by},
            )

    a, b = env.a, env.b
    for args in (
        (b.user, a.doc, a.ws, b.user),  # foreign workspace
        (b.user, a.doc, b.ws, b.user),  # foreign document claimed for own workspace
        (a.user, a.doc, a.ws, b.user),  # someone else's name
    ):
        with pytest.raises(DBAPIError, match="row-level security"):
            await insert(*args)
    await env.sql(
        "INSERT INTO workspace_members (workspace_id, user_id, role) VALUES (:w, :u, 'viewer')",
        w=a.ws,
        u=b.user,
    )
    with pytest.raises(DBAPIError, match="row-level security"):
        await insert(b.user, a.doc, a.ws, b.user)
    await env.sql(
        "UPDATE documents SET status = 'deleted', deleted_at = now() WHERE id = :d", d=a.doc
    )
    with pytest.raises(DBAPIError, match="row-level security"):
        await insert(a.user, a.doc, a.ws, a.user)


async def test_worker_reaches_only_the_leased_job(env: Env) -> None:
    """A compromised worker with one valid lease cannot touch another tenant's content."""
    await env.enqueue(env.a)
    job_a, token_a = await env.must_claim()
    await env.save(token_a, job_a, page(1, "secret of A"))
    await env.enqueue(env.b)
    job_b, token_b = await env.must_claim()
    assert job_b.document_id == env.b.doc

    async def visible(s: AsyncSession) -> int:
        return int((await s.execute(text("SELECT count(*) FROM document_elements"))).scalar_one())

    assert await env.leased(token_b, visible) == 0
    assert await env.leased(token_a, visible) == 2
    for bad in ("", "x" * 43, secrets.token_urlsafe(32)):
        assert await env.leased(bad, visible) == 0
    with pytest.raises(LeaseLostError):
        await env.save(token_b, job_a, page(2))
    # Own job id with a foreign document or workspace: rejected by the composite key.
    forged = repo.ClaimedJob(job_b.job_id, env.a.doc, env.a.ws, 1, PAGES)
    with pytest.raises(IntegrityError, match="fk_document_pages_job_id"):
        await env.save(token_b, forged, page(1))


async def test_lease_token_does_not_leak_to_the_next_transaction(env: Env) -> None:
    await env.enqueue(env.a)
    job, token = await env.must_claim()
    await env.save(token, job, page(1))
    async with env.worker.connect() as conn:
        async with conn.begin():
            await conn.execute(text("SELECT set_config('app.lease_token', :t, true)"), {"t": token})
            assert (await conn.execute(text("SELECT count(*) FROM document_pages"))).scalar() == 1
        async with conn.begin():
            assert (await conn.execute(text("SELECT count(*) FROM document_pages"))).scalar() == 0


# ---------------------------------------------------------------- least privilege -----


async def _denied(engine: AsyncEngine, sql: str) -> None:
    with pytest.raises(DBAPIError, match="permission denied"):
        async with engine.begin() as conn:
            await conn.execute(text(sql))


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM documents",
        "SELECT storage_key FROM documents",
        "UPDATE documents SET status = 'completed'",
        "SELECT * FROM processing_jobs",
        "UPDATE processing_jobs SET lease_expires_at = now() + interval '1 day'",
        "SELECT * FROM processing_attempts",
        "SELECT * FROM users",
        "SELECT * FROM workspace_members",
        "SELECT * FROM auth_sessions",
        "SELECT * FROM refresh_tokens",
        "SELECT * FROM document_events",
        "DELETE FROM document_pages",
        "DELETE FROM document_elements",
        "UPDATE document_elements SET text = 'x'",
        "UPDATE document_pages SET document_id = gen_random_uuid()",
        "TRUNCATE document_pages",
        "CREATE TABLE evil (x int)",
        "SELECT * FROM broker_resolve_input('x')",
        "SELECT app_cancel_processing(gen_random_uuid())",
        "SELECT processing_close_active(gen_random_uuid(), 'x')",
    ],
)
async def test_worker_role_privileges_are_minimal(worker_engine: AsyncEngine, sql: str) -> None:
    await _denied(worker_engine, sql)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM documents",
        "SELECT * FROM processing_jobs",
        "SELECT * FROM document_pages",
        "SELECT * FROM document_elements",
        "SELECT * FROM users",
        "SELECT worker_leased_job_id()",
        "SELECT worker_heartbeat(60)",
        "SELECT * FROM worker_claim_job('w', repeat('x', 43), 60, 'p', NULL, 'v')",
        "CREATE TABLE evil (x int)",
    ],
)
async def test_broker_role_privileges_are_minimal(broker_engine: AsyncEngine, sql: str) -> None:
    await _denied(broker_engine, sql)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT lease_token_hash FROM processing_jobs",
        "SELECT worker_id FROM processing_attempts",
        "UPDATE processing_jobs SET status = 'completed'",
        "DELETE FROM processing_jobs",
        "INSERT INTO processing_jobs (id, document_id, workspace_id, requested_by, status) "
        "VALUES (gen_random_uuid(), gen_random_uuid(), gen_random_uuid(), gen_random_uuid(), "
        "'completed')",
        "INSERT INTO processing_attempts (id) VALUES (gen_random_uuid())",
        "INSERT INTO document_pages (id) VALUES (gen_random_uuid())",
        "UPDATE document_elements SET text = 'x'",
        "DELETE FROM document_pages",
        "SELECT worker_leased_job_id()",
        "SELECT * FROM worker_claim_job('w', repeat('x', 43), 60, 'p', NULL, 'v')",
        "SELECT * FROM broker_resolve_input('x')",
        "SELECT processing_close_active(gen_random_uuid(), 'x')",
    ],
)
async def test_app_role_cannot_run_or_forge_processing(app_engine: AsyncEngine, sql: str) -> None:
    await _denied(app_engine, sql)


async def test_broker_resolves_only_a_live_lease(env: Env, broker_engine: AsyncEngine) -> None:
    async def resolve(token: str) -> Any:
        async with broker_engine.begin() as conn:
            return (
                await conn.execute(text("SELECT * FROM broker_resolve_input(:t)"), {"t": token})
            ).one_or_none()

    await env.enqueue(env.a)
    job, token = await env.must_claim()
    row = await resolve(token)
    key = await env.sql("SELECT storage_key FROM documents WHERE id = :d", d=env.a.doc)
    assert row is not None and row.storage_key == key
    assert await resolve(secrets.token_urlsafe(32)) is None
    await env.expire(job.job_id)
    assert await resolve(token) is None
    _, second = await env.must_claim("w2")
    assert await resolve(token) is None and await resolve(second) is not None
    await _deleted(env, job)
    assert await resolve(second) is None


async def test_only_token_hashes_are_stored(env: Env) -> None:
    await env.enqueue(env.a)
    _, token = await env.must_claim()
    stored = await env.sql("SELECT lease_token_hash FROM processing_jobs")
    assert stored == hashlib.sha256(token.encode()).digest()


async def test_app_orm_never_loads_lease_columns(env: Env) -> None:
    await env.enqueue(env.a)
    async with (
        create_session_factory(env.app)() as session,
        tenant_transaction(session, env.a.user),
    ):
        job = (await session.execute(select(ProcessingJob))).scalar_one()
        with pytest.raises(Exception, match="raiseload"):
            _ = job.lease_token_hash


# ---------------------------------------------------------------- stored data rules ---


@pytest.mark.parametrize(
    "bad",
    [
        PageData(1, PageStatus.FAILED, error_code="HTTP 500: secret provider text"),
        PageData(1, PageStatus.FAILED),
        PageData(0, PageStatus.COMPLETED),
        PageData(1, PageStatus.COMPLETED, (ElementData(ElementKind.HEADING, "x"),)),
        PageData(1, PageStatus.COMPLETED, (ElementData(ElementKind.TABLE, "x"),)),
        PageData(1, PageStatus.COMPLETED, (ElementData(ElementKind.OTHER, "x" * 200_001),)),
        PageData(
            1,
            PageStatus.COMPLETED,
            (ElementData(ElementKind.TABLE, data={"x": secrets.token_hex(600_000)}),),
        ),
        PageData(
            1,
            PageStatus.COMPLETED,
            (ElementData(ElementKind.OTHER, "x", bbox=(0.5, 0.1, 0.2, 0.9)),),
        ),
        PageData(1, PageStatus.COMPLETED, (ElementData(ElementKind.OTHER, "x", confidence=1.5),)),
    ],
)
async def test_invalid_results_are_rejected_whole(env: Env, bad: PageData) -> None:
    await env.enqueue(env.a)
    job, token = await env.must_claim()
    with pytest.raises(IntegrityError, match="ck_document"):
        await env.save(token, job, bad)
    assert await env.sql("SELECT count(*) FROM document_pages") == 0


@pytest.mark.parametrize(
    ("worker", "token", "lease"),
    [("bad name!", "x" * 43, 60), ("w", "short", 60), ("w", "x" * 43, 5), ("w", "x" * 43, 9999)],
)
async def test_claim_arguments_are_validated(
    worker_engine: AsyncEngine, worker: str, token: str, lease: int
) -> None:
    with pytest.raises(DBAPIError, match="invalid claim arguments"):
        async with create_session_factory(worker_engine)() as session, session.begin():
            await repo.claim(
                session,
                worker_id=worker,
                token=token,
                lease_s=lease,
                provider="p",
                model_revision=None,
                pipeline_version="v",
            )
