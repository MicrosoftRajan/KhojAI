"""Authentication endpoints.

The refresh token travels only in an HttpOnly; Secure; SameSite=Strict cookie scoped to
the auth path. The access token is returned in the body (kept in memory by the client).
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Cookie, Depends, Request, Response, status

from app.config import Settings
from app.core.client_ip import client_ip
from app.core.security import AuthServiceDep, require_csrf
from app.db.models import WorkspaceRole
from app.dependencies import DbSessionDep, SettingsDep
from app.schemas.auth import (
    LoginRequest,
    RegisterRequest,
    RegisterResponse,
    TokenResponse,
    UserOut,
)
from app.schemas.workspace import WorkspaceOut
from app.services.auth.service import IssuedTokens

router = APIRouter(prefix="/auth", tags=["auth"])

REFRESH_COOKIE = "patramiq_refresh"
RefreshCookie = Annotated[str | None, Cookie(alias=REFRESH_COOKIE, max_length=128)]


def _cookie_path(settings: Settings) -> str:
    return f"{settings.api_prefix}/auth"


def _set_refresh_cookie(response: Response, settings: Settings, tokens: IssuedTokens) -> None:
    response.set_cookie(
        REFRESH_COOKIE,
        tokens.refresh_token,
        max_age=tokens.refresh_max_age,
        path=_cookie_path(settings),
        secure=settings.refresh_cookie_secure,
        httponly=True,
        samesite="strict",
    )


def _clear_refresh_cookie(response: Response, settings: Settings) -> None:
    response.delete_cookie(
        REFRESH_COOKIE,
        path=_cookie_path(settings),
        secure=settings.refresh_cookie_secure,
        httponly=True,
        samesite="strict",
    )


@router.post("/register", status_code=status.HTTP_201_CREATED, response_model=RegisterResponse)
async def register(
    body: RegisterRequest, request: Request, session: DbSessionDep, auth: AuthServiceDep
) -> RegisterResponse:
    user, workspace = await auth.register(
        session, body.email, body.password, body.workspace_name, client_ip(request)
    )
    return RegisterResponse(
        user=UserOut(id=user.id, email=user.email_normalized),
        workspace=WorkspaceOut(
            id=workspace.id,
            name=workspace.name,
            role=WorkspaceRole.OWNER,
            created_at=workspace.created_at,
        ),
    )


@router.post("/login", response_model=TokenResponse)
async def login(
    body: LoginRequest,
    request: Request,
    response: Response,
    session: DbSessionDep,
    auth: AuthServiceDep,
    settings: SettingsDep,
) -> TokenResponse:
    tokens = await auth.login(session, body.email, body.password, client_ip(request))
    _set_refresh_cookie(response, settings, tokens)
    return TokenResponse(access_token=tokens.access_token, expires_in=tokens.expires_in)


@router.post("/refresh", response_model=TokenResponse, dependencies=[Depends(require_csrf)])
async def refresh(
    request: Request,
    response: Response,
    session: DbSessionDep,
    auth: AuthServiceDep,
    settings: SettingsDep,
    refresh_token: RefreshCookie = None,
) -> TokenResponse:
    tokens = await auth.refresh(session, refresh_token, client_ip(request))
    _set_refresh_cookie(response, settings, tokens)
    return TokenResponse(access_token=tokens.access_token, expires_in=tokens.expires_in)


@router.post(
    "/logout", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(require_csrf)]
)
async def logout(
    response: Response,
    session: DbSessionDep,
    auth: AuthServiceDep,
    settings: SettingsDep,
    refresh_token: RefreshCookie = None,
) -> Response:
    await auth.logout(session, refresh_token)
    _clear_refresh_cookie(response, settings)
    response.status_code = status.HTTP_204_NO_CONTENT
    return response
