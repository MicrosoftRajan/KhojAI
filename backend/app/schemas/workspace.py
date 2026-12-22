from __future__ import annotations

import unicodedata
import uuid
from datetime import datetime
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from app.db.models import WorkspaceRole


def _clean_name(value: str) -> str:
    value = unicodedata.normalize("NFKC", value).strip()
    if not 1 <= len(value) <= 100:
        raise ValueError("name must be 1-100 characters")
    if any(unicodedata.category(ch).startswith("C") for ch in value):
        raise ValueError("name must not contain control characters")
    return value


WorkspaceName = Annotated[str, Field(max_length=200), AfterValidator(_clean_name)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class WorkspaceCreate(_Strict):
    name: WorkspaceName


class WorkspaceUpdate(_Strict):
    name: WorkspaceName


class WorkspaceOut(BaseModel):
    id: uuid.UUID
    name: str
    role: WorkspaceRole
    created_at: datetime


class WorkspacePage(BaseModel):
    items: list[WorkspaceOut]
    next_cursor: str | None


class MemberAdd(_Strict):
    email: str = Field(min_length=3, max_length=320)
    role: WorkspaceRole


class MemberUpdate(_Strict):
    role: WorkspaceRole


class MemberOut(BaseModel):
    user_id: uuid.UUID
    email: str
    role: WorkspaceRole
    created_at: datetime
