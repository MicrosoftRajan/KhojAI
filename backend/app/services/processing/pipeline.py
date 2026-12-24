"""Extracts one leased document: render each page, parse it, normalise it, save it.

Every write goes through ``lease_transaction``, where the database refuses anything outside a
live lease. When the lease is lost, all work on the document stops at once and nothing more
is written. Logs hold ids, counts and codes, never content.
"""

from __future__ import annotations

import asyncio
import logging
import os
import random
import secrets
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal

from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import PageStatus, PageWarning
from app.db.repositories import processing as repo
from app.db.repositories.processing import ClaimedJob, LeaseLostError, PageData
from app.db.tenancy import lease_transaction
from app.services.documents.rendering import PageRenderError, RenderedPage
from app.services.leases import while_leased
from app.services.parsing.base import PIPELINE_VERSION, PageParser, ParsingError
from app.services.parsing.normalise import normalise_page
from app.services.storage.broker_client import InputUnavailableError

logger = logging.getLogger("patramiq.ingestion")

OpenInput = Callable[[str], Awaitable[int]]
RenderPage = Callable[[int, int], Awaitable[RenderedPage]]


@dataclass(frozen=True)
class PipelineLimits:
    lease_s: int = 120
    page_concurrency: int = 2
    page_tries: int = 3
    parse_timeout_s: float = 180.0
    backoff_s: float = 1.0


class _JobStoppedError(Exception):
    """The job cannot go on now: ``retry`` later, or it has ``failed``."""

    def __init__(self, outcome: Literal["retry", "failed"], code: str) -> None:
        super().__init__(code)
        self.outcome: Literal["retry", "failed"] = outcome
        self.code = code


@dataclass(frozen=True)
class _PageFailure:
    code: str
    retryable: bool


class IngestionPipeline:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        parser: PageParser,
        open_input: OpenInput,
        render: RenderPage,
        limits: PipelineLimits | None = None,
    ) -> None:
        self._sessions = sessions
        self._parser = parser
        self._open_input = open_input
        self._render = render
        self._limits = limits or PipelineLimits()

    async def run_once(self, worker_id: str, stop: asyncio.Event | None = None) -> bool:
        """Claim and process one job. False: nothing was due. ``stop``: finish the pages in
        progress, then hand the job back."""
        token = secrets.token_urlsafe(32)
        spec = self._parser.spec
        claimed_at = time.monotonic()
        async with self._sessions() as session, session.begin():
            job = await repo.claim(
                session,
                worker_id=worker_id,
                token=token,
                lease_s=self._limits.lease_s,
                provider=spec.provider,
                model_revision=spec.model_revision,
                pipeline_version=PIPELINE_VERSION,
            )
        if job is None:
            return False
        facts = {"job_id": str(job.job_id), "attempt": job.attempt}
        logger.info("job_claimed", extra=facts)
        try:
            status = await while_leased(
                self._sessions,
                repo.heartbeat,
                token,
                self._limits.lease_s,
                claimed_at,
                lambda: self._attempt(job, token, stop or asyncio.Event()),
            )
        except LeaseLostError:
            logger.warning("job_lease_lost", extra=facts)
        else:
            logger.info("job_finished", extra={**facts, "status": status})
        return True

    async def _attempt(self, job: ClaimedJob, token: str, stop: asyncio.Event) -> str:
        outcome: Literal["completed", "retry", "failed"] = "completed"
        code: str | None = None
        try:
            await self._extract(job, token, stop)
        except _JobStoppedError as exc:
            outcome, code = exc.outcome, exc.code
        except LeaseLostError:
            raise
        except Exception:
            # Type and place only; the formatter withholds database details.
            logger.error("job_error", extra={"job_id": str(job.job_id)}, exc_info=True)
            outcome, code = "retry", "internal_error"
        async with self._sessions() as session, lease_transaction(session, token):
            return await repo.finish(session, outcome, code)

    async def _extract(self, job: ClaimedJob, token: str, stop: asyncio.Event) -> None:
        if not job.page_count:
            raise _JobStoppedError("failed", "page_count_unknown")
        async with self._sessions() as session, lease_transaction(session, token):
            done = await repo.finished_pages(session, job)
        todo = [n for n in range(1, job.page_count + 1) if n not in done]
        if not todo:
            return
        try:
            fd = await self._open_input(token)
        except InputUnavailableError as exc:
            if exc.code == "lease_lost":
                raise LeaseLostError from None
            raise _JobStoppedError("retry" if exc.retryable else "failed", exc.code) from None
        try:
            failures = await self._pages(job, token, fd, todo, stop)
        finally:
            os.close(fd)
        # One page that can never succeed makes further attempts pointless.
        for failure in sorted(failures, key=lambda f: f.retryable):
            raise _JobStoppedError("retry" if failure.retryable else "failed", failure.code)
        if stop.is_set():
            raise _JobStoppedError("retry", "worker_stopped")

    async def _pages(
        self, job: ClaimedJob, token: str, fd: int, todo: list[int], stop: asyncio.Event
    ) -> list[_PageFailure]:
        remaining = iter(todo)
        failures: list[_PageFailure] = []

        async def lane() -> None:
            for number in remaining:  # shared iterator: every page goes to one lane
                if stop.is_set():
                    return
                failure = await self._page(job, token, fd, number)
                if failure is not None:
                    failures.append(failure)

        lanes = [asyncio.create_task(lane()) for _ in range(self._limits.page_concurrency)]
        try:
            await asyncio.gather(*lanes)
        finally:
            # The descriptor is closed next, so nothing may still be using it.
            for task in lanes:
                task.cancel()
            await asyncio.gather(*lanes, return_exceptions=True)
        return failures

    async def _page(self, job: ClaimedJob, token: str, fd: int, n: int) -> _PageFailure | None:
        image: RenderedPage | None = None
        failure: _PageFailure | None = None
        try:
            image = await self._render(fd, n)
            page = await self._read(image, n)
        except PageRenderError as exc:
            if exc.retryable:
                raise _JobStoppedError("retry", exc.code) from None
            failure = _PageFailure(exc.code, retryable=False)
        except ParsingError as exc:
            if exc.unavailable:
                raise _JobStoppedError("retry", exc.code) from None
            failure = _PageFailure(exc.code, exc.retryable)
        if failure is None:
            failure = await self._save(job, token, page)
        if failure is not None:
            logger.warning(
                "page_failed",
                extra={"job_id": str(job.job_id), "page": n, "reason": failure.code},
            )
            failed = PageData(
                n,
                PageStatus.FAILED,
                image_width=image.width if image else None,
                image_height=image.height if image else None,
                error_code=failure.code,
            )
            await self._save(job, token, failed)
        return failure

    async def _save(self, job: ClaimedJob, token: str, page: PageData) -> _PageFailure | None:
        try:
            async with self._sessions() as session, lease_transaction(session, token):
                await repo.save_page(session, job, page)
        except DBAPIError as exc:
            # Class 22/23: the content breaks a database rule. Another try gives the same.
            state = str(getattr(exc.orig, "sqlstate", None) or "")
            if page.status is PageStatus.FAILED or state[:2] not in ("22", "23"):
                raise
            return _PageFailure("content_rejected", retryable=False)
        return None

    async def _read(self, image: RenderedPage, n: int) -> PageData:
        """Parse and normalise, repeating what may work the next time."""
        for attempt in range(1, self._limits.page_tries + 1):
            try:
                return await self._read_once(image, n)
            except ParsingError as exc:
                if not exc.retryable or attempt == self._limits.page_tries:
                    raise
                pause = self._limits.backoff_s * 2 ** (attempt - 1)
                await asyncio.sleep(pause * random.uniform(0.5, 1.5))  # noqa: S311  # nosec B311
        raise AssertionError("unreachable")

    async def _read_once(self, image: RenderedPage, n: int) -> PageData:
        try:
            async with asyncio.timeout(self._limits.parse_timeout_s):
                raw = await self._parser.parse_page(image.png, n)
        except TimeoutError:
            raise ParsingError("provider_timeout", retryable=True) from None
        warnings = []
        if image.substituted_fonts:
            warnings.append(PageWarning.SUBSTITUTED_FONTS)
        if image.unreadable_images:
            warnings.append(PageWarning.UNREADABLE_IMAGES)
        elements = () if raw.unreadable else (found := normalise_page(raw)).elements
        if not raw.unreadable and found.downgraded:
            warnings.append(PageWarning.TABLES_AS_TEXT)
        # Nothing found on a page whose scan did not decode: that is not a blank page.
        unreadable = raw.unreadable or (not elements and bool(image.unreadable_images))
        return PageData(
            page_number=n,
            status=PageStatus.UNREADABLE if unreadable else PageStatus.COMPLETED,
            elements=elements,
            image_width=image.width,
            image_height=image.height,
            input_tokens=raw.input_tokens,
            output_tokens=raw.output_tokens,
            warnings=warnings,
        )
