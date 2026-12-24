"""Database-level defence in depth, tested directly as the patramiq_app role.

These tests bypass the application layer to prove that RLS and grants hold even if an
application bug skipped the membership filter."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from app.db.session import create_engine
from tests.integration.conftest import Api, make_it_settings

pytestmark = pytest.mark.integration


@pytest.fixture
async def app_engine(migrator_engine: AsyncEngine) -> AsyncIterator[AsyncEngine]:
    engine = create_engine(make_it_settings())
    try:
        yield engine
    finally:
        await engine.dispose()


async def _as_user(conn: AsyncConnection, user_id: str | None) -> None:
    await conn.execute(text("SELECT set_config('app.user_id', :v, true)"), {"v": user_id or ""})


@pytest.fixture
async def two_tenants(api: Api) -> tuple[dict[str, str], dict[str, str]]:
    a = await api.register("rls.a@example.com")
    b = await api.register("rls.b@example.com")
    return (
        {"user": a["user"]["id"], "ws": a["workspace"]["id"]},
        {"user": b["user"]["id"], "ws": b["workspace"]["id"]},
    )


async def test_no_tenant_context_sees_nothing(app_engine: AsyncEngine, two_tenants: object) -> None:
    async with app_engine.begin() as conn:
        for table in ("workspaces", "workspace_members"):
            count = (await conn.execute(text(f"SELECT count(*) FROM {table}"))).scalar_one()  # noqa: S608
            assert count == 0, table


async def test_tenant_sees_only_own_rows(
    app_engine: AsyncEngine, two_tenants: tuple[dict[str, str], dict[str, str]]
) -> None:
    a, b = two_tenants
    async with app_engine.begin() as conn:
        await _as_user(conn, b["user"])
        ids = {str(r[0]) for r in (await conn.execute(text("SELECT id FROM workspaces"))).all()}
        assert ids == {b["ws"]}
        members = (
            await conn.execute(
                text("SELECT count(*) FROM workspace_members WHERE workspace_id = :w"),
                {"w": a["ws"]},
            )
        ).scalar_one()
        assert members == 0
        updated = await conn.execute(
            text("UPDATE workspaces SET name = 'pwned' WHERE id = :w"), {"w": a["ws"]}
        )
        assert updated.rowcount == 0


async def test_cross_tenant_membership_insert_denied(
    app_engine: AsyncEngine, two_tenants: tuple[dict[str, str], dict[str, str]]
) -> None:
    a, b = two_tenants
    with pytest.raises(DBAPIError, match="row-level security"):
        async with app_engine.begin() as conn:
            await _as_user(conn, b["user"])
            await conn.execute(
                text(
                    "INSERT INTO workspace_members (workspace_id, user_id, role) "
                    "VALUES (:w, :u, 'owner')"
                ),
                {"w": a["ws"], "u": b["user"]},
            )


async def test_forged_bootstrap_on_foreign_workspace_denied(
    app_engine: AsyncEngine, two_tenants: tuple[dict[str, str], dict[str, str]]
) -> None:
    """B creates an empty workspace claiming A as creator: insert itself is denied."""
    a, b = two_tenants
    with pytest.raises(DBAPIError, match="row-level security"):
        async with app_engine.begin() as conn:
            await _as_user(conn, b["user"])
            await conn.execute(
                text("INSERT INTO workspaces (id, name, created_by) VALUES (:i, 'x', :c)"),
                {"i": str(uuid.uuid4()), "c": a["user"]},
            )


@pytest.mark.parametrize(
    ("sql", "fragment"),
    [
        ("CREATE TABLE evil (x int)", "permission denied"),
        ("UPDATE auth_events SET kind = 'login_ok'", "permission denied"),
        ("DELETE FROM auth_events", "permission denied"),
        ("DELETE FROM users", "permission denied"),
        ("SELECT * FROM alembic_version", "permission denied"),
        ("DROP TABLE users", "must be owner"),
        ("ALTER TABLE workspaces DISABLE ROW LEVEL SECURITY", "must be owner"),
        ("SET ROLE patramiq_migrator", "permission denied"),
    ],
)
async def test_app_role_privileges_are_minimal(
    app_engine: AsyncEngine, two_tenants: object, sql: str, fragment: str
) -> None:
    with pytest.raises(DBAPIError, match=fragment):
        async with app_engine.begin() as conn:
            await conn.execute(text(sql))


async def test_tenant_context_does_not_leak_across_transactions(
    app_engine: AsyncEngine, two_tenants: tuple[dict[str, str], dict[str, str]]
) -> None:
    _, b = two_tenants
    async with app_engine.connect() as conn:
        async with conn.begin():
            await _as_user(conn, b["user"])
            assert (await conn.execute(text("SELECT count(*) FROM workspaces"))).scalar_one() == 1
        async with conn.begin():  # same pooled connection, new transaction
            assert (await conn.execute(text("SELECT count(*) FROM workspaces"))).scalar_one() == 0


# ---------------- SECURITY DEFINER / schema privilege hardening (catalog level) ----------

_DEFINERS_SQL = """
SELECT p.oid::regprocedure::text AS sig,
       pg_get_userbyid(p.proowner) AS owner,
       coalesce(array_to_string(p.proconfig, ','), '') AS config,
       EXISTS (SELECT 1 FROM aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) a
               WHERE a.grantee = 0 AND a.privilege_type = 'EXECUTE') AS public_exec,
       ARRAY(SELECT r FROM unnest(ARRAY['patramiq_app', 'patramiq_worker', 'patramiq_broker',
                                      'patramiq_indexer']) r
             WHERE has_function_privilege(r, p.oid, 'EXECUTE')) AS executors
FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
WHERE n.nspname = 'public' AND p.prosecdef
ORDER BY 1
"""


async def test_security_definer_functions_are_hardened(migrator_engine: AsyncEngine) -> None:
    async with migrator_engine.connect() as conn:
        rows = (await conn.execute(text(_DEFINERS_SQL))).mappings().all()
    app, worker, broker = ["patramiq_app"], ["patramiq_worker"], ["patramiq_broker"]
    indexer = ["patramiq_indexer"]
    assert {r["sig"]: r["executors"] for r in rows} == {
        "app_member_workspace_ids()": app,
        "app_owner_workspace_ids()": app,
        "app_can_bootstrap_owner(uuid,uuid,text)": app,
        "app_editor_workspace_ids()": app,
        "app_cancel_processing(uuid)": app,
        "worker_leased_job_id()": worker,
        "worker_claim_job(text,text,integer,text,text,text)": worker,
        "worker_heartbeat(integer)": worker,
        "worker_finish_job(text,text)": worker,
        "broker_resolve_input(text)": broker,
        "processing_close_active(uuid,text)": [],
        "processing_on_document_deleted()": [],
        "app_request_indexing(uuid)": app,
        "app_reserve_ask(uuid,text,text,text,integer,integer,integer,integer)": app,
        "app_settle_ask(uuid,text,integer,integer,integer)": app,
        "indexer_leased_source()": indexer,
        "indexer_claim_job(text,integer,uuid,text)": indexer,
        "indexer_heartbeat(integer)": indexer,
        "indexer_finish_job(text,text,integer,integer)": indexer,
        "embedding_close_active(uuid,text)": [],
        "embedding_enqueue(uuid,uuid,uuid,uuid)": [],
        "embedding_on_extraction_completed()": [],
        "embedding_on_document_deleted()": [],
    }, "unexpected SECURITY DEFINER function set: review and harden any new one"
    for r in rows:
        assert r["owner"] == "patramiq_migrator", r
        assert "search_path=pg_catalog, pg_temp" in r["config"], r
        assert r["public_exec"] is False, r


async def test_all_app_functions_deny_public_execute(migrator_engine: AsyncEngine) -> None:
    sql = """
    SELECT p.proname FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
    WHERE n.nspname = 'public' AND EXISTS (
        SELECT 1 FROM aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) a
        WHERE a.grantee = 0 AND a.privilege_type = 'EXECUTE')
    """
    async with migrator_engine.connect() as conn:
        assert (await conn.execute(text(sql))).all() == []


async def test_future_functions_default_to_no_public_execute(migrator_engine: AsyncEngine) -> None:
    async with migrator_engine.begin() as conn:
        await conn.execute(
            text("CREATE FUNCTION public.zz_probe() RETURNS int LANGUAGE sql AS 'SELECT 1'")
        )
        public_exec = (
            await conn.execute(
                text(
                    "SELECT EXISTS (SELECT 1 FROM pg_proc p, aclexplode(coalesce(p.proacl, "
                    "acldefault('f', p.proowner))) a WHERE p.proname = 'zz_probe' "
                    "AND a.grantee = 0 AND a.privilege_type = 'EXECUTE')"
                )
            )
        ).scalar_one()
        await conn.execute(text("DROP FUNCTION public.zz_probe()"))
    assert public_exec is False


@pytest.mark.parametrize(
    "sql",
    [
        "CREATE FUNCTION public.app_current_user_id_x() RETURNS int LANGUAGE sql AS 'SELECT 1'",
        "CREATE TABLE public.workspace_members_shadow (x int)",
        "CREATE VIEW public.v AS SELECT 1",
    ],
)
async def test_app_role_cannot_create_objects_in_public(
    app_engine: AsyncEngine, two_tenants: object, sql: str
) -> None:
    with pytest.raises(DBAPIError, match="permission denied for schema public"):
        async with app_engine.begin() as conn:
            await conn.execute(text(sql))


# ---------------------------------------------------------------- documents (Phase 3) -

_DOC_INSERT = text(
    "INSERT INTO documents (id, workspace_id, uploaded_by, display_name, storage_key, "
    "mime_type, size_bytes, sha256, status) VALUES (:id, :ws, :by, 'x.pdf', :key, "
    "'application/pdf', 10, :sha, 'uploaded')"
)


def _doc_params(ws: str, by: str) -> dict[str, object]:
    import hashlib
    import secrets

    return {
        "id": str(uuid.uuid4()),
        "ws": ws,
        "by": by,
        "key": f"{ws}/{secrets.token_urlsafe(24)}.pdf",
        "sha": hashlib.sha256(secrets.token_bytes(8)).digest(),
    }


async def test_documents_rls_isolates_tenants(
    app_engine: AsyncEngine,
    migrator_engine: AsyncEngine,
    two_tenants: tuple[dict[str, str], dict[str, str]],
) -> None:
    a, b = two_tenants
    async with migrator_engine.begin() as conn:  # owner bypasses RLS: seed A's document
        await conn.execute(_DOC_INSERT, _doc_params(a["ws"], a["user"]))
    for user in (None, b["user"]):
        async with app_engine.begin() as conn:
            await _as_user(conn, user)
            assert (await conn.execute(text("SELECT count(*) FROM documents"))).scalar_one() == 0
            updated = await conn.execute(text("UPDATE documents SET status = 'failed'"))
            assert updated.rowcount == 0
    async with app_engine.begin() as conn:
        await _as_user(conn, a["user"])
        assert (await conn.execute(text("SELECT count(*) FROM documents"))).scalar_one() == 1


async def test_documents_app_role_updates_only_lifecycle_columns(
    app_engine: AsyncEngine,
    migrator_engine: AsyncEngine,
    two_tenants: tuple[dict[str, str], dict[str, str]],
) -> None:
    a, _ = two_tenants
    async with migrator_engine.begin() as conn:
        await conn.execute(_DOC_INSERT, _doc_params(a["ws"], a["user"]))
    async with app_engine.begin() as conn:
        columns = (
            await conn.execute(
                text(
                    "SELECT attname, "
                    "has_column_privilege(current_user, attrelid, attnum, 'UPDATE') "
                    "FROM pg_attribute WHERE attrelid = 'public.documents'::regclass "
                    "AND attnum > 0 AND NOT attisdropped"
                )
            )
        ).all()
    updatable = {name for name, allowed in columns if allowed}
    assert updatable == {"status", "deleted_at", "updated_at"}
    # Even the workspace owner cannot rewrite identity or storage columns.
    for name in sorted({name for name, _ in columns} - updatable):
        with pytest.raises(DBAPIError, match="permission denied"):
            async with app_engine.begin() as conn:
                await _as_user(conn, a["user"])
                await conn.execute(text(f"UPDATE documents SET {name} = {name}"))  # noqa: S608
    async with app_engine.begin() as conn:
        await _as_user(conn, a["user"])
        updated = await conn.execute(text("UPDATE documents SET status = 'failed'"))
        assert updated.rowcount == 1


async def test_documents_insert_into_foreign_workspace_denied(
    app_engine: AsyncEngine, two_tenants: tuple[dict[str, str], dict[str, str]]
) -> None:
    a, b = two_tenants
    with pytest.raises(DBAPIError, match="row-level security"):
        async with app_engine.begin() as conn:
            await _as_user(conn, b["user"])
            await conn.execute(_DOC_INSERT, _doc_params(a["ws"], b["user"]))


async def test_documents_uploader_cannot_be_spoofed(
    app_engine: AsyncEngine, two_tenants: tuple[dict[str, str], dict[str, str]]
) -> None:
    a, b = two_tenants
    with pytest.raises(DBAPIError, match="row-level security"):
        async with app_engine.begin() as conn:
            await _as_user(conn, a["user"])
            await conn.execute(_DOC_INSERT, _doc_params(a["ws"], b["user"]))


async def test_documents_viewer_can_read_but_not_write_at_db(
    app_engine: AsyncEngine,
    migrator_engine: AsyncEngine,
    two_tenants: tuple[dict[str, str], dict[str, str]],
) -> None:
    a, b = two_tenants
    async with migrator_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO workspace_members (workspace_id, user_id, role) "
                "VALUES (:ws, :u, 'viewer')"
            ),
            {"ws": a["ws"], "u": b["user"]},
        )
        await conn.execute(_DOC_INSERT, _doc_params(a["ws"], a["user"]))
    async with app_engine.begin() as conn:
        await _as_user(conn, b["user"])
        assert (await conn.execute(text("SELECT count(*) FROM documents"))).scalar_one() == 1
        updated = await conn.execute(text("UPDATE documents SET status = 'failed'"))
        assert updated.rowcount == 0  # UPDATE policy is editor-only
    with pytest.raises(DBAPIError, match="row-level security"):
        async with app_engine.begin() as conn:
            await _as_user(conn, b["user"])
            await conn.execute(_DOC_INSERT, _doc_params(a["ws"], b["user"]))


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM documents",
        "DELETE FROM document_events",
        "UPDATE document_events SET reason = 'tampered'",
        "TRUNCATE documents",
    ],
)
async def test_app_role_cannot_hard_delete_documents_or_tamper_audit(
    app_engine: AsyncEngine, two_tenants: object, sql: str
) -> None:
    with pytest.raises(DBAPIError, match="permission denied"):
        async with app_engine.begin() as conn:
            await conn.execute(text(sql))
