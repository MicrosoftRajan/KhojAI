"""PatramIQ FastAPI application factory."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.api.v1.router import api_router
from app.config import Settings, get_settings
from app.core.exceptions import register_exception_handlers
from app.core.logging import configure_logging
from app.core.middleware import (
    BodySizeLimitMiddleware,
    RequestContextMiddleware,
    SecurityHeadersMiddleware,
)
from app.core.security import CSRF_HEADER
from app.db.session import create_engine, create_session_factory
from app.services.auth.service import AuthService
from app.services.documents.service import DocumentService
from app.services.embeddings.factory import build_embedder
from app.services.indexing.service import IndexingService
from app.services.llm.factory import build_llm
from app.services.processing.service import ProcessingService
from app.services.rag.retrieval import Retriever
from app.services.rag.service import AskService
from app.services.storage.local import LocalStorageBackend
from app.services.vectorstore.chunk_index import index_opener
from app.services.vectorstore.qdrant_provider import create_qdrant_client
from app.services.workspaces.service import WorkspaceService

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings: Settings = app.state.settings
    # Clients connect lazily: startup succeeds even if a dependency is down, and
    # /health/ready reports it. Nothing secret is logged.
    engine = create_engine(settings)
    app.state.db_engine = engine
    app.state.session_factory = create_session_factory(engine)
    app.state.qdrant = create_qdrant_client(settings)
    # Fails startup if the storage root is unsafe (symlink, wrong owner, not a directory).
    app.state.document_service = DocumentService(
        settings, LocalStorageBackend(settings.storage_local_root)
    )
    app.state.processing_service = ProcessingService(settings, app.state.document_service)
    app.state.indexing_service = IndexingService(settings, app.state.document_service)
    app.state.retriever = Retriever(
        build_embedder(settings, timeout_s=settings.query_embed_timeout_s, tries=2),
        index_opener(app.state.qdrant),
    )
    llm = build_llm(settings)
    app.state.ask_service = AskService(
        settings, app.state.workspace_service, app.state.document_service, app.state.retriever, llm
    )
    logger.info("startup", extra={"env": settings.env})
    try:
        yield
    finally:
        if llm is not None:
            await llm.close()
        await app.state.qdrant.close()
        await engine.dispose()
        logger.info("shutdown")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level)

    docs_enabled = settings.expose_docs and not settings.is_production_like
    app = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        lifespan=lifespan,
        docs_url=f"{settings.api_prefix}/docs" if docs_enabled else None,
        redoc_url=None,
        openapi_url=f"{settings.api_prefix}/openapi.json" if docs_enabled else None,
    )
    app.state.settings = settings
    app.state.auth_service = AuthService(settings)
    app.state.workspace_service = WorkspaceService(settings)

    register_exception_handlers(app)
    app.include_router(api_router, prefix=settings.api_prefix)

    # Middleware: the last one added is outermost.
    if settings.cors_allowed_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_allowed_origins,
            allow_credentials=True,  # refresh-token cookie
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
            allow_headers=["Authorization", "Content-Type", CSRF_HEADER],
            max_age=600,
        )
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.trusted_hosts)
    app.add_middleware(
        BodySizeLimitMiddleware,
        default_limit=settings.max_request_body_bytes,
        # Exact upload route only; enforced on the stream, incl. chunked bodies.
        path_limits={
            f"{settings.api_prefix}/documents/upload": settings.max_upload_bytes,
            f"{settings.api_prefix}/chat/ask": 16 * 1024,
        },
    )
    docs_paths = frozenset(
        p for p in (app.docs_url, app.openapi_url, f"{app.docs_url}/oauth2-redirect") if p
    )
    app.add_middleware(
        SecurityHeadersMiddleware, hsts=settings.is_production_like, docs_paths=docs_paths
    )
    app.add_middleware(RequestContextMiddleware)
    return app


def get_app() -> FastAPI:
    """Uvicorn factory entrypoint: ``uvicorn app.main:get_app --factory``."""
    return create_app()
