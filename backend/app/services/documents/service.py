"""Document use cases: upload, list, get, delete.

Upload pipeline (each step fails closed; nothing is accepted until every check passes):
  authz (route dependency, before any body byte) -> media type / declared length ->
  atomic per-user throttle -> stream to a private staging file (size cap, idle + total
  timeouts, SHA-256, strict %PDF- signature at offset 0) -> sandboxed structural probe ->
  duplicate check -> atomic promote -> insert row -> (on any failure) remove promoted file;
  staging is always removed.

Audit events are committed in their own transactions so failures are recorded even when
the request fails. They contain ids and reason codes only (no filenames or content).
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from datetime import timedelta

import anyio
from anyio import to_thread
from sqlalchemy import func, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.core.exceptions import (
    AppError,
    ConflictError,
    NotFoundError,
    PayloadTooLargeError,
    PermissionDeniedError,
    RateLimitedError,
    RequestTimeoutError,
    ServiceUnavailableError,
    UnsupportedMediaTypeError,
)
from app.db.models import Document, DocumentStatus, WorkspaceRole
from app.db.repositories import documents as doc_repo
from app.db.tenancy import tenant_transaction
from app.services.auth import throttle
from app.services.documents.validation import (
    SIGNATURE_PREFIX_LEN,
    ProbeResult,
    ValidationUnavailableError,
    check_signature,
    invalid_signature,
    normalize_filename,
    probe_pdf,
    probe_pdf_isolated,
)
from app.services.storage import StagingFile, StorageBackend, StorageError, new_storage_key
from app.services.workspaces.service import decode_cursor, encode_cursor

logger = logging.getLogger(__name__)

PDF_MIME = "application/pdf"
UPLOAD_WINDOW_S = 3600
_DUPLICATE_INDEX = "uq_documents_workspace_id_sha256_live"


class DuplicateDocumentError(ConflictError):
    code = "duplicate_document"
    message = "A document with identical content already exists in this workspace."

    def __init__(self, existing_id: uuid.UUID | None) -> None:
        super().__init__()
        if existing_id is not None:
            # Only ever raised for members of the same workspace: no cross-tenant leak.
            self.extra["document_id"] = str(existing_id)


class StorageUnavailableError(ServiceUnavailableError):
    code = "storage_unavailable"
    message = "Document storage is temporarily unavailable."


@dataclass(frozen=True)
class UploadRequest:
    workspace_id: uuid.UUID
    user_id: uuid.UUID
    filename: str | None
    content_type: str | None
    content_length: int | None
    ip_hmac: bytes | None
    body: AsyncIterator[bytes]


class DocumentService:
    def __init__(self, settings: Settings, storage: StorageBackend) -> None:
        self._settings = settings
        self._storage = storage
        # Per-process resource guards (memory, disk I/O, CPU of this instance). The
        # cross-instance *rate* limit is the Postgres-backed reservation below.
        self._upload_slots = anyio.CapacityLimiter(settings.upload_concurrency)
        self._probe_slots = anyio.CapacityLimiter(settings.pdf_probe_concurrency)

    # ---- audit ------------------------------------------------------------------------
    async def record(self, session: AsyncSession, kind: str, **fields: object) -> None:
        async with tenant_transaction(session, None):
            await doc_repo.record_event(session, kind, **fields)  # type: ignore[arg-type]

    async def _reserve_upload(self, session: AsyncSession, req: UploadRequest) -> None:
        """Atomic check-and-reserve (advisory lock per user): parallel uploads cannot
        exceed the hourly budget, across all API instances."""
        retry: int | None = None
        async with tenant_transaction(session, None):
            await throttle.lock(session, throttle.LockNamespace.UPLOAD_USER, req.user_id.bytes)
            now = await throttle.db_now(session)
            count, oldest = await doc_repo.count_user_events_since(
                session, req.user_id, "upload_attempt", now - timedelta(seconds=UPLOAD_WINDOW_S)
            )
            if count >= self._settings.upload_max_per_hour:
                retry = throttle.window_remaining(oldest, UPLOAD_WINDOW_S, now)
            await doc_repo.record_event(
                session,
                "upload_throttled" if retry is not None else "upload_attempt",
                user_id=req.user_id,
                workspace_id=req.workspace_id,
                ip_hmac=req.ip_hmac,
            )
        if retry is not None:
            raise RateLimitedError(retry)

    # ---- upload -----------------------------------------------------------------------
    async def upload(self, session: AsyncSession, req: UploadRequest) -> Document:
        """Caller must already have authorised ``req.user_id`` as editor+ of the workspace."""
        try:
            self._check_declared(req)
        except AppError as exc:
            await self._rejected(session, req, exc.code)
            raise
        await self._reserve_upload(session, req)

        async with self._upload_slots:
            try:
                document = await self._accept(session, req)
            except AppError as exc:
                await self._rejected(session, req, exc.code)
                raise
            except StorageError:
                logger.error("document_storage_error", exc_info=True)
                await self._rejected(session, req, "storage_unavailable")
                raise StorageUnavailableError from None
            except Exception:
                await self._rejected(session, req, "internal_error")
                raise
        await self.record(
            session,
            "upload_ok",
            user_id=req.user_id,
            workspace_id=req.workspace_id,
            document_id=document.id,
            ip_hmac=req.ip_hmac,
        )
        logger.info(
            "document_uploaded",
            extra={"document_id": str(document.id), "workspace_id": str(req.workspace_id)},
        )
        return document

    def _check_declared(self, req: UploadRequest) -> None:
        media_type = (req.content_type or "").split(";", 1)[0].strip().lower()
        if media_type != PDF_MIME:
            raise UnsupportedMediaTypeError("Only application/pdf uploads are supported.")
        if req.content_length is not None and req.content_length > self._settings.max_upload_bytes:
            raise PayloadTooLargeError

    async def _rejected(self, session: AsyncSession, req: UploadRequest, reason: str) -> None:
        logger.info("document_upload_rejected", extra={"reason": reason})
        await self.record(
            session,
            "upload_rejected",
            user_id=req.user_id,
            workspace_id=req.workspace_id,
            ip_hmac=req.ip_hmac,
            reason=reason[:48],
        )

    async def _accept(self, session: AsyncSession, req: UploadRequest) -> Document:
        staging = await to_thread.run_sync(self._storage.open_staging)
        try:
            await self._receive(req.body, staging)
            await to_thread.run_sync(staging.finish)
            probe = await self._probe(staging)
            digest = staging.sha256()
            async with tenant_transaction(session, req.user_id):
                existing = await doc_repo.find_live_by_hash(session, req.workspace_id, digest)
            if existing is not None:
                raise DuplicateDocumentError(existing)

            key = new_storage_key(req.workspace_id)
            await to_thread.run_sync(self._storage.promote, staging, key)
            try:
                async with tenant_transaction(session, req.user_id):
                    document = Document(
                        id=uuid.uuid4(),
                        workspace_id=req.workspace_id,
                        uploaded_by=req.user_id,
                        display_name=normalize_filename(req.filename),
                        storage_key=key,
                        mime_type=PDF_MIME,  # server-determined, never the client's claim
                        size_bytes=staging.size,
                        sha256=digest,
                        page_count=probe.page_count,
                        status=DocumentStatus.UPLOADED.value,
                    )
                    session.add(document)
                    await session.flush()
                    await session.refresh(document)
            except IntegrityError as exc:
                await self._discard(key)
                if _DUPLICATE_INDEX in str(exc.orig):  # lost a concurrent identical upload
                    async with tenant_transaction(session, req.user_id):
                        winner = await doc_repo.find_live_by_hash(session, req.workspace_id, digest)
                    raise DuplicateDocumentError(winner) from None
                raise
            except BaseException:
                await self._discard(key)
                raise
            return document
        finally:
            with anyio.CancelScope(shield=True):
                await to_thread.run_sync(staging.abort)

    async def _probe(self, staging: StagingFile) -> ProbeResult:
        s = self._settings
        try:
            with anyio.fail_after(s.pdf_probe_queue_timeout_s):
                await self._probe_slots.acquire()
        except TimeoutError:
            logger.warning("pdf_probe_queue_timeout")
            raise ValidationUnavailableError from None
        try:
            if s.pdf_probe_mode == "isolated":
                return await probe_pdf_isolated(
                    staging.local_path,
                    socket_path=s.pdf_probe_socket,
                    max_pages=s.max_pdf_pages,
                    timeout_s=s.pdf_probe_service_timeout_s,
                )
            return await probe_pdf(
                staging.local_path,
                max_pages=s.max_pdf_pages,
                timeout_s=s.pdf_probe_timeout_s,
                memory_mb=s.pdf_probe_memory_mb,
                cpu_s=s.pdf_probe_cpu_s,
            )
        finally:
            self._probe_slots.release()

    async def _receive(self, body: AsyncIterator[bytes], staging: StagingFile) -> None:
        s = self._settings
        deadline = anyio.current_time() + s.upload_total_timeout_s
        head = b""
        checked = False
        iterator = body.__aiter__()
        while True:
            remaining = deadline - anyio.current_time()
            if remaining <= 0:
                raise RequestTimeoutError
            try:
                with anyio.fail_after(min(s.upload_idle_timeout_s, remaining)):
                    chunk = await iterator.__anext__()
            except StopAsyncIteration:
                break
            except TimeoutError:
                raise RequestTimeoutError from None
            if not chunk:
                continue
            if staging.size + len(head) + len(chunk) > s.max_upload_bytes:
                raise PayloadTooLargeError
            if not checked:
                # Hold bytes back until the signature is verified: nothing that is not a
                # PDF header ever reaches disk.
                head += chunk
                if len(head) < SIGNATURE_PREFIX_LEN:
                    continue
                check_signature(head)
                checked = True
                chunk, head = head, b""
            await to_thread.run_sync(staging.write, chunk)
        if not checked:
            raise invalid_signature()  # empty or shorter than a PDF header

    async def _discard(self, key: str) -> None:
        with anyio.CancelScope(shield=True):
            try:
                await to_thread.run_sync(self._storage.delete, key)
            except StorageError:
                # Left for scripts/reconcile_storage.py (orphan detection).
                logger.error("document_orphan_cleanup_failed", exc_info=True)

    # ---- read -------------------------------------------------------------------------
    async def list_documents(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID,
        limit: int,
        cursor: str | None,
    ) -> tuple[Sequence[Document], str | None]:
        before = decode_cursor(cursor) if cursor else None
        async with tenant_transaction(session, user_id):
            items = await doc_repo.list_live(session, workspace_id, limit + 1, before)
        has_more = len(items) > limit
        items = items[:limit]
        next_cursor = (
            encode_cursor(items[-1].created_at, items[-1].id) if has_more and items else None
        )
        return items, next_cursor

    async def get(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        document_id: uuid.UUID,
        ip_hmac: bytes | None,
    ) -> Document:
        async with tenant_transaction(session, user_id):
            found = await doc_repo.get_visible(session, document_id, user_id)
        if found is None:
            await self._denied(session, user_id, document_id, ip_hmac, "not_found_or_not_member")
            raise NotFoundError
        return found[0]

    async def _denied(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        document_id: uuid.UUID,
        ip_hmac: bytes | None,
        reason: str,
    ) -> None:
        logger.warning(
            "document_access_denied",
            extra={"user_id": str(user_id), "document_id": str(document_id), "reason": reason},
        )
        await self.record(
            session,
            "access_denied",
            user_id=user_id,
            document_id=document_id,
            ip_hmac=ip_hmac,
            reason=reason,
        )

    # ---- delete -----------------------------------------------------------------------
    async def delete(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        document_id: uuid.UUID,
        ip_hmac: bytes | None,
    ) -> None:
        """Soft delete then remove bytes. Idempotent from the API's view: the document
        disappears immediately; if byte removal fails the row stays ``deleting`` and
        scripts/reconcile_storage.py finishes it."""
        async with tenant_transaction(session, user_id):
            found = await doc_repo.get_visible(session, document_id, user_id)
        if found is None:
            await self._denied(session, user_id, document_id, ip_hmac, "not_found_or_not_member")
            raise NotFoundError
        if not found[1].at_least(WorkspaceRole.EDITOR):
            # A member already knows the document exists: 403, not 404.
            await self._denied(session, user_id, document_id, ip_hmac, "insufficient_role")
            raise PermissionDeniedError

        key: str | None = None
        workspace_id: uuid.UUID | None = None
        async with tenant_transaction(session, user_id):
            # Row lock serialises concurrent deletes; the loser re-evaluates the
            # deleted_at filter after the wait and sees nothing.
            locked = await doc_repo.get_visible(session, document_id, user_id, for_update=True)
            if locked is not None:
                doc = locked[0]
                doc.status = DocumentStatus.DELETING.value
                doc.deleted_at = func.now()
                key, workspace_id = doc.storage_key, doc.workspace_id
        if key is None:
            raise NotFoundError

        await self.record(
            session,
            "delete",
            user_id=user_id,
            workspace_id=workspace_id,
            document_id=document_id,
            ip_hmac=ip_hmac,
        )
        try:
            await to_thread.run_sync(self._storage.delete, key)
        except StorageError:
            logger.error(
                "document_storage_delete_failed",
                extra={"document_id": str(document_id)},
                exc_info=True,
            )
            await self.record(
                session,
                "delete_storage_failed",
                user_id=user_id,
                workspace_id=workspace_id,
                document_id=document_id,
                reason="storage_error",
            )
            return
        async with tenant_transaction(session, user_id):
            await session.execute(
                update(Document)
                .where(Document.id == document_id, Document.status == DocumentStatus.DELETING.value)
                .values(status=DocumentStatus.DELETED.value)
            )
        logger.info("document_deleted", extra={"document_id": str(document_id)})
