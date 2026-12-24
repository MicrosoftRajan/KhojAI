"""Phase 3 document management: functional flow and security controls, against real
Postgres (app role, RLS) and a private per-test storage root."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import uuid
from collections import Counter
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.logging import JsonFormatter
from app.services.documents.reconcile import reconcile
from app.services.storage import StorageError, new_storage_key
from app.services.storage.local import LocalStorageBackend
from tests import pdf_fixtures as fx
from tests.integration.conftest import Api, ApiFactory, User

pytestmark = pytest.mark.integration


# ---------------------------------------------------------------- helpers ------------


@dataclass
class World:
    api: Api
    owner: User  # owner of WA
    editor: User  # editor in WA
    viewer: User  # viewer in WA
    outsider: User  # owner of WB only

    @property
    def wa(self) -> str:
        return self.owner.workspace_id


async def _add_member(owner: User, ws: str, email: str, role: str) -> None:
    r = await owner.client.post(
        f"/api/v1/workspaces/{ws}/members", json={"email": email, "role": role}, headers=owner.auth
    )
    assert r.status_code == 201, r.text


async def _world(api: Api) -> World:
    owner = await api.user("doc.owner@example.com")
    editor = await api.user("doc.editor@example.com")
    viewer = await api.user("doc.viewer@example.com")
    outsider = await api.user("doc.outsider@example.com")
    await _add_member(owner, owner.workspace_id, editor.email, "editor")
    await _add_member(owner, owner.workspace_id, viewer.email, "viewer")
    return World(api, owner, editor, viewer, outsider)


@pytest.fixture
async def world(api: Api) -> World:
    return await _world(api)


async def upload(
    user: User,
    ws: str,
    data: bytes | AsyncIterator[bytes],
    *,
    filename: str = "report.pdf",
    content_type: str | None = "application/pdf",
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    h = {**user.auth, "X-PatramIQ-Filename": quote(filename)}
    if content_type is not None:
        h["Content-Type"] = content_type
    h.update(headers or {})
    return await user.client.post(
        "/api/v1/documents/upload", params={"workspace_id": ws}, content=data, headers=h
    )


def stored_files(root: Path) -> list[Path]:
    """Every regular file under the storage root, staging included."""
    return sorted(p for p in root.rglob("*") if p.is_file() or p.is_symlink())


async def scalar(engine: AsyncEngine, sql: str, **params: Any) -> Any:
    async with engine.connect() as conn:
        return (await conn.execute(text(sql), params)).scalar()


def body_sans_request_id(r: httpx.Response) -> dict[str, Any]:
    err = dict(r.json()["error"])
    err.pop("request_id", None)
    return err


# ---------------------------------------------------------------- functional ---------


async def test_upload_list_get_delete_lifecycle(
    world: World, storage_root: Path, migrator_engine: AsyncEngine
) -> None:
    data = fx.valid_pdf(3, salt=b"lifecycle")
    r = await upload(world.editor, world.wa, data, filename="Quarterly Report.pdf")
    assert r.status_code == 201, r.text
    doc = r.json()
    assert doc["status"] == "uploaded"
    assert doc["page_count"] == 3
    assert doc["size_bytes"] == len(data)
    assert doc["sha256"] == hashlib.sha256(data).hexdigest()
    assert doc["mime_type"] == "application/pdf"
    assert doc["display_name"] == "Quarterly Report.pdf"
    assert doc["workspace_id"] == world.wa and doc["uploaded_by"] == world.editor.id
    # No internal storage details in the API.
    assert "storage_key" not in doc and str(storage_root) not in r.text

    files = [p for p in stored_files(storage_root) if ".staging" not in p.parts]
    assert len(files) == 1 and files[0].read_bytes() == data
    assert files[0].stat().st_mode & 0o777 == 0o600

    listed = await world.viewer.client.get(
        "/api/v1/documents", params={"workspace_id": world.wa}, headers=world.viewer.auth
    )
    assert listed.status_code == 200 and [d["id"] for d in listed.json()["items"]] == [doc["id"]]
    got = await world.viewer.client.get(f"/api/v1/documents/{doc['id']}", headers=world.viewer.auth)
    assert got.status_code == 200 and got.json()["id"] == doc["id"]

    d = await world.editor.client.delete(
        f"/api/v1/documents/{doc['id']}", headers=world.editor.auth
    )
    assert d.status_code == 204
    assert stored_files(storage_root) == [] or all(
        ".staging" in p.parts for p in stored_files(storage_root)
    )
    status = await scalar(
        migrator_engine,
        "SELECT status || ':' || (deleted_at IS NOT NULL) FROM documents WHERE id = :i",
        i=doc["id"],
    )
    assert status == "deleted:true"  # tombstone kept (retention policy), bytes gone
    got = await world.viewer.client.get(f"/api/v1/documents/{doc['id']}", headers=world.viewer.auth)
    assert got.status_code == 404
    listed = await world.viewer.client.get(
        "/api/v1/documents", params={"workspace_id": world.wa}, headers=world.viewer.auth
    )
    assert listed.json()["items"] == []


async def test_pagination_is_bounded_and_cursor_is_validated(world: World) -> None:
    for _ in range(3):
        assert (await upload(world.editor, world.wa, fx.unique_pdf())).status_code == 201
    seen: list[str] = []
    cursor = None
    while True:
        params: dict[str, Any] = {"workspace_id": world.wa, "limit": 2}
        if cursor:
            params["cursor"] = cursor
        r = await world.owner.client.get(
            "/api/v1/documents", params=params, headers=world.owner.auth
        )
        assert r.status_code == 200
        seen += [d["id"] for d in r.json()["items"]]
        cursor = r.json()["next_cursor"]
        if not cursor:
            break
    assert len(seen) == 3 and len(set(seen)) == 3
    for params in ({"limit": 51}, {"limit": 0}, {"cursor": "garbage"}, {"cursor": "x" * 201}):
        r = await world.owner.client.get(
            "/api/v1/documents",
            params={"workspace_id": world.wa, **params},
            headers=world.owner.auth,
        )
        assert r.status_code == 422, params


# ---------------------------------------------------------------- authn / authz ------


async def test_unauthenticated_requests_rejected_before_body(
    world: World, storage_root: Path
) -> None:
    c = world.api.client()
    r = await c.post(
        "/api/v1/documents/upload",
        params={"workspace_id": world.wa},
        content=fx.valid_pdf(),
        headers={"Content-Type": "application/pdf"},
    )
    assert r.status_code == 401
    for method, path in (
        ("GET", "/api/v1/documents"),
        ("GET", f"/api/v1/documents/{uuid.uuid4()}"),
        ("DELETE", f"/api/v1/documents/{uuid.uuid4()}"),
    ):
        r = await c.request(method, path, params={"workspace_id": world.wa})
        assert r.status_code == 401
    assert stored_files(storage_root) == []


async def test_upload_requires_editor_membership(
    world: World, storage_root: Path, migrator_engine: AsyncEngine
) -> None:
    r = await upload(world.outsider, world.wa, fx.valid_pdf())
    assert r.status_code == 404  # non-member: no existence oracle
    r = await upload(world.viewer, world.wa, fx.valid_pdf())
    assert r.status_code == 403
    r = await upload(world.owner, str(uuid.uuid4()), fx.valid_pdf())
    assert r.status_code == 404
    assert stored_files(storage_root) == []  # rejected before any byte was stored
    reasons = await scalar(
        migrator_engine,
        "SELECT string_agg(reason, ',' ORDER BY reason) FROM document_events "
        "WHERE kind = 'access_denied'",
    )
    assert reasons == "insufficient_role,not_member,not_member"


async def test_cross_workspace_access_is_indistinguishable_from_missing(world: World) -> None:
    r = await upload(world.owner, world.wa, fx.valid_pdf())
    doc_id = r.json()["id"]
    missing = await world.outsider.client.get(
        f"/api/v1/documents/{uuid.uuid4()}", headers=world.outsider.auth
    )
    assert missing.status_code == 404
    for method in ("GET", "DELETE"):
        r = await world.outsider.client.request(
            method, f"/api/v1/documents/{doc_id}", headers=world.outsider.auth
        )
        assert r.status_code == 404
        assert body_sans_request_id(r) == body_sans_request_id(missing)
        assert "report" not in r.text  # no metadata leaks
    r = await world.outsider.client.get(
        "/api/v1/documents", params={"workspace_id": world.wa}, headers=world.outsider.auth
    )
    assert r.status_code == 404
    # The document is untouched.
    r = await world.owner.client.get(f"/api/v1/documents/{doc_id}", headers=world.owner.auth)
    assert r.status_code == 200


async def test_viewer_can_read_but_not_delete(world: World) -> None:
    doc_id = (await upload(world.owner, world.wa, fx.valid_pdf())).json()["id"]
    r = await world.viewer.client.get(f"/api/v1/documents/{doc_id}", headers=world.viewer.auth)
    assert r.status_code == 200
    r = await world.viewer.client.delete(f"/api/v1/documents/{doc_id}", headers=world.viewer.auth)
    assert r.status_code == 403
    r = await world.owner.client.get(f"/api/v1/documents/{doc_id}", headers=world.owner.auth)
    assert r.status_code == 200


async def test_removed_member_loses_access_immediately(world: World) -> None:
    doc_id = (await upload(world.owner, world.wa, fx.valid_pdf())).json()["id"]
    r = await world.owner.client.delete(
        f"/api/v1/workspaces/{world.wa}/members/{world.viewer.id}", headers=world.owner.auth
    )
    assert r.status_code == 204
    r = await world.viewer.client.get(f"/api/v1/documents/{doc_id}", headers=world.viewer.auth)
    assert r.status_code == 404


def test_no_route_serves_file_contents(api: Api) -> None:
    """Only metadata endpoints exist: nothing returns stored bytes (no download route)."""
    paths = api.app.openapi()["paths"]
    routes = {
        (method.upper(), path)
        for path, ops in paths.items()
        if path.startswith("/api/v1/documents")
        for method in ops
    }
    assert routes == {
        ("POST", "/api/v1/documents/upload"),
        ("GET", "/api/v1/documents"),
        ("GET", "/api/v1/documents/{document_id}"),
        ("DELETE", "/api/v1/documents/{document_id}"),
        # Extracted text and job state only, never the file.
        ("POST", "/api/v1/documents/{document_id}/process"),
        ("GET", "/api/v1/documents/{document_id}/processing"),
        ("POST", "/api/v1/documents/{document_id}/processing/cancel"),
        ("GET", "/api/v1/documents/{document_id}/pages"),
        ("GET", "/api/v1/documents/{document_id}/pages/{number}"),
        ("GET", "/api/v1/documents/{document_id}/index"),
        ("POST", "/api/v1/documents/{document_id}/index"),
    }
    for ops in paths.values():
        for op in ops.values():
            content = op.get("responses", {}).get("200", {}).get("content", {})
            assert "application/pdf" not in content and "application/octet-stream" not in content


# ---------------------------------------------------------------- file validation ----


@pytest.mark.parametrize(
    ("data", "filename", "code"),
    [
        (fx.EXE, "invoice.pdf", "invalid_file_signature"),  # fake extension
        (fx.PNG, "scan.pdf", "invalid_file_signature"),  # MIME spoof (header says PDF)
        (fx.HTML, "page.pdf", "invalid_file_signature"),
        (fx.ZIP, "archive.pdf", "invalid_file_signature"),
        (fx.polyglot_leading_garbage(), "poly.pdf", "invalid_file_signature"),
        (b"", "empty.pdf", "invalid_file_signature"),
        (b"%PDF-1", "short.pdf", "invalid_file_signature"),
        (fx.truncated_pdf(), "broken.pdf", "pdf_malformed"),
        (fx.garbage_after_header(), "noise.pdf", "pdf_malformed"),
        (fx.encrypted_pdf(), "secret.pdf", "pdf_encrypted"),
    ],
)
async def test_invalid_files_rejected_and_cleaned_up(
    world: World,
    storage_root: Path,
    migrator_engine: AsyncEngine,
    data: bytes,
    filename: str,
    code: str,
) -> None:
    r = await upload(world.editor, world.wa, data, filename=filename)
    assert r.status_code == 422, r.text
    assert r.json()["error"]["code"] == code
    assert stored_files(storage_root) == []  # staging removed, nothing promoted
    assert await scalar(migrator_engine, "SELECT count(*) FROM documents") == 0
    assert (
        await scalar(
            migrator_engine,
            "SELECT reason FROM document_events WHERE kind = 'upload_rejected'",
        )
        == code
    )


async def test_page_bomb_rejected(api_factory: ApiFactory, storage_root: Path) -> None:
    api = await api_factory(max_pdf_pages=5)
    w = await _world(api)
    r = await upload(w.editor, w.wa, fx.valid_pdf(6))
    assert r.status_code == 422 and r.json()["error"]["code"] == "pdf_page_limit"
    assert stored_files(storage_root) == []


@pytest.mark.parametrize(
    "content_type", [None, "multipart/form-data; boundary=x", "image/png", "application/x-pdf"]
)
async def test_wrong_content_type_rejected(world: World, content_type: str | None) -> None:
    r = await upload(world.editor, world.wa, fx.valid_pdf(), content_type=content_type)
    assert r.status_code == 415


async def test_content_type_parameters_are_tolerated(world: World) -> None:
    r = await upload(
        world.editor, world.wa, fx.valid_pdf(), content_type="Application/PDF; charset=binary"
    )
    assert r.status_code == 201
    assert r.json()["mime_type"] == "application/pdf"  # server-determined


async def test_oversized_upload_rejected_declared_and_streamed(
    api_factory: ApiFactory, storage_root: Path
) -> None:
    api = await api_factory(max_upload_bytes=4096)
    w = await _world(api)
    big = fx.valid_pdf() + b"%" + b"x" * 8192
    r = await upload(w.editor, w.wa, big)  # Content-Length declared
    assert r.status_code == 413

    async def chunked() -> AsyncIterator[bytes]:  # no Content-Length at all
        yield b"%PDF-1.7\n"
        for _ in range(10):
            yield b"x" * 1024

    r = await upload(w.editor, w.wa, chunked())
    assert r.status_code == 413
    assert stored_files(storage_root) == []


async def test_slow_upload_times_out(api_factory: ApiFactory, storage_root: Path) -> None:
    api = await api_factory(upload_idle_timeout_s=0.2)
    w = await _world(api)

    async def slow() -> AsyncIterator[bytes]:
        yield b"%PDF-1.7\n"
        await asyncio.sleep(1.0)
        yield b"late"

    r = await upload(w.editor, w.wa, slow())
    assert r.status_code == 408
    assert stored_files(storage_root) == []


@pytest.mark.parametrize(
    ("filename", "expected"),
    [
        ("../../../../etc/passwd.pdf", "passwd.pdf"),
        ("..\\..\\windows\\win.ini.pdf", "win.ini.pdf"),
        ("/absolute/path/x.pdf", "x.pdf"),
        ("invoice\u202efdp.exe", "invoicefdp.exe"),
        ("..", "document.pdf"),
    ],
)
async def test_path_traversal_filenames_are_display_only(
    world: World, storage_root: Path, filename: str, expected: str
) -> None:
    r = await upload(world.editor, world.wa, fx.unique_pdf(), filename=filename)
    assert r.status_code == 201
    assert r.json()["display_name"] == expected
    for p in stored_files(storage_root):
        assert p.resolve().is_relative_to(storage_root.resolve())  # noqa: ASYNC240
        assert p.name.endswith(".pdf") and len(p.name) == 36  # random key, not the filename


async def test_symlink_attack_on_workspace_directory(
    world: World, storage_root: Path, tmp_path: Path, migrator_engine: AsyncEngine
) -> None:
    outside = tmp_path / "attacker-controlled"
    outside.mkdir()
    (storage_root / world.wa).symlink_to(outside, target_is_directory=True)
    r = await upload(world.editor, world.wa, fx.valid_pdf())
    assert r.status_code == 503 and r.json()["error"]["code"] == "storage_unavailable"
    assert str(storage_root) not in r.text and "symlink" not in r.text
    assert list(outside.iterdir()) == []
    assert await scalar(migrator_engine, "SELECT count(*) FROM documents") == 0


# ---------------------------------------------------------------- duplicates/races ---


async def test_duplicate_upload_conflicts_until_deleted(world: World) -> None:
    data = fx.unique_pdf()
    first = await upload(world.editor, world.wa, data)
    assert first.status_code == 201
    second = await upload(world.owner, world.wa, data, filename="other-name.pdf")
    assert second.status_code == 409
    assert second.json()["error"]["code"] == "duplicate_document"
    assert second.json()["error"]["document_id"] == first.json()["id"]
    # Same bytes in another workspace are independent (no cross-tenant signal).
    assert (await upload(world.outsider, world.outsider.workspace_id, data)).status_code == 201
    d = await world.owner.client.delete(
        f"/api/v1/documents/{first.json()['id']}", headers=world.owner.auth
    )
    assert d.status_code == 204
    assert (await upload(world.editor, world.wa, data)).status_code == 201


async def test_concurrent_identical_uploads_store_exactly_one(
    world: World, storage_root: Path, migrator_engine: AsyncEngine
) -> None:
    data = fx.unique_pdf()
    results = await asyncio.gather(*(upload(world.editor, world.wa, data) for _ in range(10)))
    assert Counter(r.status_code for r in results) == Counter({201: 1, 409: 9})
    assert len(stored_files(storage_root)) == 1
    assert await scalar(migrator_engine, "SELECT count(*) FROM documents") == 1


async def test_concurrent_distinct_uploads_all_succeed(world: World, storage_root: Path) -> None:
    results = await asyncio.gather(
        *(upload(world.editor, world.wa, fx.unique_pdf()) for _ in range(8))
    )
    assert [r.status_code for r in results] == [201] * 8
    assert len(stored_files(storage_root)) == 8


async def test_upload_rate_limit_is_atomic(api_factory: ApiFactory, storage_root: Path) -> None:
    api = await api_factory(upload_max_per_hour=3)
    w = await _world(api)
    results = await asyncio.gather(*(upload(w.editor, w.wa, fx.unique_pdf()) for _ in range(6)))
    codes = Counter(r.status_code for r in results)
    assert codes == Counter({201: 3, 429: 3}), codes
    assert all("retry-after" in r.headers for r in results if r.status_code == 429)
    assert len(stored_files(storage_root)) == 3


async def test_concurrent_deletes_are_serialised(world: World) -> None:
    doc_id = (await upload(world.owner, world.wa, fx.valid_pdf())).json()["id"]
    results = await asyncio.gather(
        world.owner.client.delete(f"/api/v1/documents/{doc_id}", headers=world.owner.auth),
        world.editor.client.delete(f"/api/v1/documents/{doc_id}", headers=world.editor.auth),
    )
    assert sorted(r.status_code for r in results) == [204, 404]


# ---------------------------------------------------------------- failure injection --


class _FailingPromote(LocalStorageBackend):
    def promote(self, staging: Any, key: str) -> None:
        raise StorageError("injected promote failure")


class _FailingDelete(LocalStorageBackend):
    def delete(self, key: str) -> bool:
        raise StorageError("injected delete failure")


async def test_storage_failure_during_upload_leaves_nothing(
    world: World, storage_root: Path, migrator_engine: AsyncEngine
) -> None:
    world.api.app.state.document_service._storage = _FailingPromote(storage_root)
    r = await upload(world.editor, world.wa, fx.valid_pdf())
    assert r.status_code == 503 and r.json()["error"]["code"] == "storage_unavailable"
    assert "injected" not in r.text
    assert stored_files(storage_root) == []
    assert await scalar(migrator_engine, "SELECT count(*) FROM documents") == 0


async def test_database_failure_during_upload_removes_promoted_file(
    world: World, storage_root: Path, migrator_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A name longer than the column allows makes the INSERT fail inside Postgres.
    monkeypatch.setattr("app.services.documents.service.normalize_filename", lambda _raw: "n" * 400)
    r = await upload(world.editor, world.wa, fx.valid_pdf())
    assert r.status_code == 500
    assert r.json()["error"]["code"] == "internal_error"
    assert stored_files(storage_root) == []  # promoted object was discarded
    assert await scalar(migrator_engine, "SELECT count(*) FROM documents") == 0


async def test_partial_delete_failure_is_recoverable(
    world: World, storage_root: Path, migrator_engine: AsyncEngine
) -> None:
    doc_id = (await upload(world.editor, world.wa, fx.valid_pdf())).json()["id"]
    world.api.app.state.document_service._storage = _FailingDelete(storage_root)
    r = await world.editor.client.delete(f"/api/v1/documents/{doc_id}", headers=world.editor.auth)
    assert r.status_code == 204  # gone from the API immediately
    assert (
        await world.editor.client.get(f"/api/v1/documents/{doc_id}", headers=world.editor.auth)
    ).status_code == 404
    assert await scalar(
        migrator_engine, "SELECT status FROM documents WHERE id = :i", i=doc_id
    ) == ("deleting")
    assert len(stored_files(storage_root)) == 1  # bytes still present
    assert (
        await scalar(
            migrator_engine,
            "SELECT count(*) FROM document_events WHERE kind = 'delete_storage_failed'",
        )
        == 1
    )

    dry = await reconcile(migrator_engine, LocalStorageBackend(storage_root), apply=False)
    assert dry.finished_deletes == 1 and len(stored_files(storage_root)) == 1
    report = await reconcile(migrator_engine, LocalStorageBackend(storage_root), apply=True)
    assert report.finished_deletes == 1 and report.errors == []
    assert stored_files(storage_root) == []
    assert await scalar(
        migrator_engine, "SELECT status FROM documents WHERE id = :i", i=doc_id
    ) == ("deleted")


async def test_reconciler_removes_old_orphans_only_and_purges_tombstones(
    world: World, storage_root: Path, migrator_engine: AsyncEngine
) -> None:
    keep = (await upload(world.editor, world.wa, fx.unique_pdf())).json()["id"]
    storage = LocalStorageBackend(storage_root)
    # Orphans: one old (crash between promote and insert), one fresh (in-flight upload).
    for age in (7200, 0):
        staging = storage.open_staging()
        staging.write(fx.unique_pdf())
        key = new_storage_key(uuid.UUID(world.wa))
        storage.promote(staging, key)
        old = (storage_root / key).stat().st_mtime - age
        os.utime(storage_root / key, (old, old))
    gone = (await upload(world.editor, world.wa, fx.unique_pdf())).json()["id"]
    await world.editor.client.delete(f"/api/v1/documents/{gone}", headers=world.editor.auth)
    async with migrator_engine.begin() as conn:
        await conn.execute(
            text("UPDATE documents SET deleted_at = now() - interval '120 days' WHERE id = :i"),
            {"i": gone},
        )

    report = await reconcile(migrator_engine, storage, apply=True)
    assert report.orphans == 1 and report.purged == 1 and report.errors == []
    assert len([p for p in stored_files(storage_root) if ".staging" not in p.parts]) == 2
    async with migrator_engine.connect() as conn:
        ids = {str(r[0]) for r in (await conn.execute(text("SELECT id FROM documents"))).all()}
    assert ids == {keep}
    assert (
        await scalar(migrator_engine, "SELECT count(*) FROM document_events WHERE kind = 'purged'")
        == 1
    )
    with pytest.raises(ValueError, match="purge_days"):
        await reconcile(migrator_engine, storage, apply=True, purge_days=7)


# ---------------------------------------------------------------- audit & logs -------


async def test_audit_events_and_logs_contain_no_content_or_filenames(
    world: World, migrator_engine: AsyncEngine, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    secret_name = "Confidential-Merger-Plan.pdf"
    data = fx.valid_pdf(salt=b"top-secret-content")
    ok = await upload(world.editor, world.wa, data, filename=secret_name)
    assert ok.status_code == 201
    await upload(world.editor, world.wa, fx.EXE, filename=secret_name)
    await world.outsider.client.get(
        f"/api/v1/documents/{ok.json()['id']}", headers=world.outsider.auth
    )
    await world.editor.client.delete(
        f"/api/v1/documents/{ok.json()['id']}", headers=world.editor.auth
    )

    kinds = await scalar(
        migrator_engine,
        "SELECT string_agg(DISTINCT kind, ',' ORDER BY kind) FROM document_events",
    )
    assert kinds == "access_denied,delete,upload_attempt,upload_ok,upload_rejected"
    async with migrator_engine.connect() as conn:
        rows = (await conn.execute(text("SELECT * FROM document_events"))).mappings().all()
    dump = repr(rows)
    assert "Confidential" not in dump and "top-secret" not in dump
    assert all(r["ip_hmac"] is None or len(r["ip_hmac"]) == 32 for r in rows)

    formatted = "\n".join(JsonFormatter().format(rec) for rec in caplog.records)
    for leaked in ("Confidential", "top-secret", "%PDF", world.editor.token, "203.0.113.10"):
        assert leaked not in formatted


async def test_tiny_chunks_are_reassembled_and_signature_checked_before_disk(
    world: World, storage_root: Path
) -> None:
    data = fx.unique_pdf()

    async def one_byte_at_a_time(payload: bytes) -> AsyncIterator[bytes]:
        for i in range(len(payload)):
            yield payload[i : i + 1]

    r = await upload(world.editor, world.wa, one_byte_at_a_time(data[:4096] + data[4096:]))
    assert r.status_code == 201 and r.json()["sha256"] == hashlib.sha256(data).hexdigest()
    before = stored_files(storage_root)
    r = await upload(world.editor, world.wa, one_byte_at_a_time(fx.EXE))
    assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_file_signature"
    assert stored_files(storage_root) == before
