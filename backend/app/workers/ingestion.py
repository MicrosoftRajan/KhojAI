"""Ingestion worker process: extracts one document at a time until told to stop.

    python -m app.workers.ingestion [--healthcheck]

Holds its own database password and nothing else: no storage, signing keys or Qdrant access.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import os
import sys

from app.core.logging import configure_logging
from app.db.session import create_engine, create_session_factory
from app.services.documents.rendering import render_page
from app.services.parsing.base import PageParser
from app.services.parsing.fixture import FixtureParser
from app.services.parsing.patram import PatramParser
from app.services.processing.pipeline import IngestionPipeline, PipelineLimits
from app.services.storage.broker_client import open_input
from app.workers import runtime
from app.workers.settings import IngestionSettings

logger = logging.getLogger("patramiq.ingestion")


def build_parser(settings: IngestionSettings) -> PageParser:
    if settings.parser_provider == "patram":
        return PatramParser(
            settings.patram_socket,
            timeout_s=settings.parse_timeout_s,
            max_tokens=settings.parse_max_tokens,
        )
    logger.warning("fixture_parser_active: extracted text is synthetic")
    return FixtureParser()


async def main() -> None:
    settings = IngestionSettings()
    configure_logging(settings.log_level)
    stop = runtime.stop_on_signals()
    engine = create_engine(settings, "patramiq-worker")
    parser = build_parser(settings)
    pipeline = IngestionPipeline(
        create_session_factory(engine),
        parser,
        functools.partial(open_input, socket_path=settings.broker_socket),
        functools.partial(
            render_page, socket_path=settings.render_socket, timeout_s=settings.render_timeout_s
        ),
        PipelineLimits(
            lease_s=settings.lease_s,
            page_concurrency=settings.page_concurrency,
            page_tries=settings.page_tries,
            parse_timeout_s=settings.parse_timeout_s,
        ),
    )
    worker_id = f"ingestion-{os.uname().nodename}"[:64]
    try:
        await runtime.serve(
            functools.partial(pipeline.run_once, worker_id), stop, settings.poll_interval_s
        )
    finally:
        await parser.aclose()
        await engine.dispose()


if __name__ == "__main__":
    if sys.argv[1:] == ["--healthcheck"]:
        raise SystemExit(runtime.healthcheck())
    asyncio.run(main())
