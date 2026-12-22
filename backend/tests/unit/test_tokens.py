"""JWT access-token verification: every forgery/tampering case must be rejected."""

from __future__ import annotations

import base64
import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
import pytest

from app.config import Settings
from app.core.exceptions import AuthenticationError
from app.services.auth.tokens import TokenService, hash_refresh_token, new_refresh_token

KEY = b"k" * 32
OTHER = b"o" * 32


def _settings(**over: Any) -> Settings:
    keys = {"k1": base64.urlsafe_b64encode(KEY).decode()}
    return Settings(env="test", jwt_signing_keys=json.dumps(keys), **over)


@pytest.fixture
def svc() -> TokenService:
    return TokenService(_settings())


def _claims(**over: Any) -> dict[str, Any]:
    now = datetime.now(UTC)
    base: dict[str, Any] = {
        "iss": "patramiq",
        "aud": "patramiq-api",
        "sub": str(uuid.uuid4()),
        "sid": str(uuid.uuid4()),
        "jti": "j",
        "typ": "access",
        "iat": now,
        "nbf": now,
        "exp": now + timedelta(minutes=5),
    }
    base.update(over)
    return {k: v for k, v in base.items() if v is not None}


def _forge(claims: dict[str, Any], key: bytes = KEY, alg: str = "HS256", kid: str = "k1") -> str:
    return jwt.encode(claims, key, algorithm=alg, headers={"kid": kid})


def test_roundtrip(svc: TokenService) -> None:
    uid, sid = uuid.uuid4(), uuid.uuid4()
    claims = svc.decode_access(svc.issue_access(uid, sid))
    assert (claims.user_id, claims.session_id) == (uid, sid)


def test_token_contains_no_pii_or_roles(svc: TokenService) -> None:
    payload = jwt.decode(
        svc.issue_access(uuid.uuid4(), uuid.uuid4()), options={"verify_signature": False}
    )
    assert set(payload) == {"iss", "aud", "sub", "sid", "jti", "typ", "iat", "nbf", "exp"}


def _alg_none_token() -> str:
    header = base64.urlsafe_b64encode(b'{"alg":"none","kid":"k1","typ":"JWT"}').rstrip(b"=")
    body = base64.urlsafe_b64encode(
        json.dumps(_claims(), default=lambda d: int(d.timestamp())).encode()
    ).rstrip(b"=")
    return f"{header.decode()}.{body.decode()}."


@pytest.mark.parametrize(
    "token_factory",
    [
        pytest.param(_alg_none_token, id="alg_none"),
        pytest.param(lambda: _forge(_claims(), alg="HS512", key=KEY * 2), id="alg_hs512"),
        pytest.param(lambda: _forge(_claims(), key=OTHER), id="wrong_key"),
        pytest.param(lambda: _forge(_claims(), kid="unknown"), id="unknown_kid"),
        pytest.param(
            lambda: _forge(_claims(exp=datetime.now(UTC) - timedelta(minutes=1))), id="expired"
        ),
        pytest.param(
            lambda: _forge(_claims(nbf=datetime.now(UTC) + timedelta(minutes=5))), id="nbf_future"
        ),
        pytest.param(lambda: _forge(_claims(aud="other")), id="wrong_aud"),
        pytest.param(lambda: _forge(_claims(iss="evil")), id="wrong_iss"),
        pytest.param(lambda: _forge(_claims(typ="refresh")), id="wrong_typ"),
        pytest.param(lambda: _forge(_claims(sid=None)), id="missing_sid"),
        pytest.param(lambda: _forge(_claims(jti=None)), id="missing_jti"),
        pytest.param(lambda: _forge(_claims(exp=None)), id="missing_exp"),
        pytest.param(lambda: _forge(_claims(sub="not-a-uuid")), id="bad_sub"),
        pytest.param(lambda: "x" * 3000, id="oversized"),
        pytest.param(lambda: "garbage", id="garbage"),
        pytest.param(lambda: "", id="empty"),
    ],
)
def test_jwt_rejects(svc: TokenService, token_factory: Any) -> None:
    with pytest.raises(AuthenticationError):
        svc.decode_access(token_factory())


def test_rotation_old_kid_still_verifies() -> None:
    keys = {
        "old": base64.urlsafe_b64encode(OTHER).decode(),
        "new": base64.urlsafe_b64encode(KEY).decode(),
    }
    old_svc = TokenService(
        Settings(env="test", jwt_signing_keys=json.dumps(keys), jwt_active_kid="old")
    )
    new_svc = TokenService(
        Settings(env="test", jwt_signing_keys=json.dumps(keys), jwt_active_kid="new")
    )
    token = old_svc.issue_access(uuid.uuid4(), uuid.uuid4())
    assert jwt.get_unverified_header(token)["kid"] == "old"
    new_svc.decode_access(token)  # verified with the retained old key


def test_refresh_tokens_are_random_and_hashed() -> None:
    raw1, h1 = new_refresh_token()
    raw2, h2 = new_refresh_token()
    assert raw1 != raw2 and h1 != h2
    assert len(h1) == 32 and hash_refresh_token(raw1) == h1


@pytest.mark.parametrize("bad", ["", "short", "x" * 44, "a" * 42 + "!", "a" * 200])
def test_malformed_refresh_token_rejected(bad: str) -> None:
    with pytest.raises(AuthenticationError):
        hash_refresh_token(bad)
