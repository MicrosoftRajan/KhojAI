"""Questions about the documents of a workspace. Every member may ask; 404 for everyone else."""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from typing import Any

from fastapi import APIRouter, Request

from app.api.v1.processing import CallerDep
from app.core.security import AskServiceDep
from app.dependencies import DbSessionDep
from app.schemas.chat import AskIn, AskOut

router = APIRouter(prefix="/chat", tags=["chat"])

_POLL_S = 0.5


async def _while_connected[T](request: Request, work: Coroutine[Any, Any, T]) -> T | None:
    """Stops the work, and with it the paid model call, when the client goes away."""
    task = asyncio.create_task(work)
    try:
        while not (await asyncio.wait({task}, timeout=_POLL_S))[0]:
            if await request.is_disconnected():
                return None
        return task.result()
    finally:
        if not task.done():
            task.cancel()
            await asyncio.wait({task})


@router.post("/ask", response_model=AskOut)
async def ask(
    body: AskIn, request: Request, caller: CallerDep, session: DbSessionDep, service: AskServiceDep
) -> AskOut | None:
    """Do not retry automatically: every call may cost tokens."""
    answer = await _while_connected(
        request,
        service.ask(
            session,
            caller,
            body.workspace_id,
            body.question,
            body.document_ids,
            body.answer_language,
        ),
    )
    return AskOut.of(answer) if answer else None
