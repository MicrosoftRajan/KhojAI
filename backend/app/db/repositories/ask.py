"""Limits and usage of question answering. App role, inside ``tenant_transaction``."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession


@dataclass(frozen=True)
class Reservation:
    request_id: uuid.UUID | None
    refusal: str | None  # not_member, user_hour, user_active or workspace_day
    retry_after: int


async def reserve(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    *,
    provider: str,
    model_id: str,
    prompt_version: str,
    tokens: int,
    user_hour: int,
    user_active: int,
    workspace_day: int,
) -> Reservation:
    call = func.app_reserve_ask(
        workspace_id,
        provider,
        model_id,
        prompt_version,
        tokens,
        user_hour,
        user_active,
        workspace_day,
    ).table_valued("request_id", "refusal", "retry_after")
    row = (await session.execute(select(call))).one()
    return Reservation(row.request_id, row.refusal, row.retry_after)


async def settle(
    session: AsyncSession,
    request_id: uuid.UUID,
    outcome: str,
    input_tokens: int | None,
    output_tokens: int | None,
    latency_ms: int,
) -> bool:
    """False if the request is not an open one of this user."""
    call = func.app_settle_ask(request_id, outcome, input_tokens, output_tokens, latency_ms)
    return bool((await session.execute(select(call))).scalar_one())
