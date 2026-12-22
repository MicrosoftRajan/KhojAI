from __future__ import annotations

import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.workspace import WorkspaceName, WorkspaceOut


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)


class RegisterRequest(_Strict):
    # Syntax/normalisation and password policy are enforced in the service so that the
    # rules live in one place; these bounds only cap input size.
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=128)
    workspace_name: WorkspaceName | None = None


class LoginRequest(_Strict):
    email: str = Field(min_length=1, max_length=320)
    password: str = Field(min_length=1, max_length=128)


class UserOut(BaseModel):
    id: uuid.UUID
    email: str


class RegisterResponse(BaseModel):
    user: UserOut
    workspace: WorkspaceOut


class TokenResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"  # noqa: S105 - OAuth2 token type, not a secret
    expires_in: int
