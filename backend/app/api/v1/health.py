"""Liveness and readiness probes.

``/health`` reveals nothing about dependencies. ``/health/ready`` reports per-component
status as ok/unavailable only (no error text, hosts or versions); expose it to the
orchestrator, not the public internet.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Literal

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.db.session import ping as db_ping
from app.dependencies import EngineDep, QdrantDep, SettingsDep
from app.services.vectorstore.qdrant_provider import ping as qdrant_ping

logger = logging.getLogger(__name__)
router = APIRouter(tags=["health"])

ComponentStatus = Literal["ok", "unavailable"]


class LivenessResponse(BaseModel):
    status: Literal["ok"]


class ReadinessResponse(BaseModel):
    status: Literal["ready", "not_ready"]
    components: dict[str, ComponentStatus]


@router.get("/health", response_model=LivenessResponse)
async def liveness() -> LivenessResponse:
    return LivenessResponse(status="ok")


async def _probe(
    name: str, check: Callable[[], Awaitable[None]], limit_s: float
) -> ComponentStatus:
    try:
        async with asyncio.timeout(limit_s):
            await check()
        return "ok"
    except Exception as exc:  # report, don't propagate; details stay server-side
        logger.warning(
            "readiness_probe_failed", extra={"component": name, "error_type": type(exc).__name__}
        )
        return "unavailable"


@router.get("/health/ready", response_model=ReadinessResponse)
async def readiness(settings: SettingsDep, engine: EngineDep, qdrant: QdrantDep) -> JSONResponse:
    timeout = settings.readiness_timeout_s
    db_status, qdrant_status = await asyncio.gather(
        _probe("database", lambda: db_ping(engine), timeout),
        _probe("qdrant", lambda: qdrant_ping(qdrant), timeout),
    )
    components: dict[str, ComponentStatus] = {"database": db_status, "qdrant": qdrant_status}
    ready = all(v == "ok" for v in components.values())
    body = ReadinessResponse(status="ready" if ready else "not_ready", components=components)
    return JSONResponse(body.model_dump(), status_code=200 if ready else 503)
