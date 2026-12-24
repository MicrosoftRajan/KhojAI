from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from app.config import ServiceSettings, Settings
from app.workers.settings import (
    BrokerSettings,
    IndexAdminSettings,
    IndexerSettings,
    IngestionSettings,
)


def qdrant_token(claims: Any) -> str:
    """Shaped like a Qdrant token; built here so that no token-like string is committed."""
    return f"h.{base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip('=')}.s"


_READ = {"collection": "chunks", "access": "r"}
READ_TOKEN = qdrant_token({"access": [_READ], "exp": 4_000_000_000})

SECURE_PROD: dict[str, Any] = {
    "env": "prod",
    "trusted_hosts": ["api.example.com"],
    "cors_allowed_origins": ["https://app.example.com"],
    "db_ssl_mode": "verify-full",
    "db_ssl_root_cert": Path("/run/secrets/db_ca.crt"),
    "db_user": "patramiq_app",
    "db_password": "a-strong-password",
    "qdrant_url": "https://qdrant.internal:6333",
    "qdrant_api_key": READ_TOKEN,
    "jwt_signing_keys": json.dumps({"k1": base64.urlsafe_b64encode(b"k" * 32).decode()}),
    "identifier_hash_key": "i" * 40,
    "anthropic_api_key": "llm-key-canary",
    "llm_real_documents_approved": True,
    "ask_min_similarity": 0.8,
}


def test_secure_prod_config_is_accepted() -> None:
    s = Settings(**SECURE_PROD)
    assert s.is_production_like


@pytest.mark.parametrize(
    ("override", "expected_fragment"),
    [
        ({"expose_docs": True}, "expose_docs"),
        ({"cors_allowed_origins": ["*"]}, "cors_allowed_origins"),
        ({"trusted_hosts": ["*"]}, "trusted_hosts"),
        ({"db_ssl_mode": "disable"}, "db_ssl_mode"),
        ({"db_ssl_root_cert": None}, "db_ssl_root_cert"),
        ({"db_password": ""}, "db_password"),
        ({"db_user": "postgres"}, "db_user"),
        ({"qdrant_api_key": None}, "qdrant_api_key"),
        ({"embedding_provider": "fake"}, "embedding_provider"),
        ({"embedding_model": "unknown"}, "catalog"),
        ({"llm_provider": "fake"}, "llm_provider"),
        ({"anthropic_api_key": None}, "anthropic_api_key"),
        ({"anthropic_api_key": " "}, "anthropic_api_key"),
        ({"llm_real_documents_approved": False}, "llm_real_documents_approved"),
        ({"ask_min_similarity": None}, "ask_min_similarity"),
        ({"qdrant_url": "http://qdrant:6333"}, "qdrant_url"),
        ({"log_level": "DEBUG"}, "log_level"),
        ({"db_user": "patramiq_migrator"}, "db_user"),
        ({"cors_allowed_origins": []}, "cors_allowed_origins"),
        ({"cors_allowed_origins": ["http://app.example.com"]}, "https"),
        ({"jwt_signing_keys": None}, "jwt_signing_keys"),
        ({"identifier_hash_key": None}, "identifier_hash_key"),
        ({"refresh_cookie_secure": False}, "refresh_cookie_secure"),
        ({"pdf_probe_mode": "subprocess"}, "pdf_probe_mode"),
    ],
)
def test_prod_rejects_insecure_settings(override: dict[str, Any], expected_fragment: str) -> None:
    with pytest.raises(ValidationError) as exc:
        Settings(**{**SECURE_PROD, **override})
    assert expected_fragment in str(exc.value)


@pytest.mark.parametrize(
    "credential",
    [
        "an-opaque-admin-key",
        "a.b.c",
        qdrant_token(["not", "an", "object"]),
        qdrant_token({"exp": 4_000_000_000}),  # Qdrant's default would make this an admin
        qdrant_token({"access": "m", "exp": 4_000_000_000}),
        qdrant_token({"access": "r", "exp": 4_000_000_000}),  # every collection
        qdrant_token({"access": [], "exp": 4_000_000_000}),
        qdrant_token({"access": [_READ, {**_READ, "access": "rw"}], "exp": 4_000_000_000}),
        qdrant_token({"access": [_READ]}),  # never expires
    ],
)
def test_prod_refuses_an_overpowered_qdrant_credential(credential: str) -> None:
    with pytest.raises(ValidationError, match="read-only collection token") as exc:
        Settings(**{**SECURE_PROD, "qdrant_api_key": credential})
    assert credential not in str(exc.value)


def test_insecure_qdrant_http_allowed_only_when_acknowledged() -> None:
    s = Settings(
        **{
            **SECURE_PROD,
            "qdrant_url": "http://qdrant:6333",
            "qdrant_allow_insecure_transport": True,
        }
    )
    assert s.qdrant_url.startswith("http://")


def test_validation_error_never_echoes_secret_values() -> None:
    with pytest.raises(ValidationError) as exc:
        Settings(**{**SECURE_PROD, "expose_docs": True})
    text = str(exc.value)
    assert "a-strong-password" not in text
    assert READ_TOKEN not in text


def test_secrets_hidden_in_repr_and_url() -> None:
    s = Settings(**SECURE_PROD)
    assert "a-strong-password" not in repr(s)
    assert "a-strong-password" not in str(s.database_url())  # SQLAlchemy masks password


def test_database_url_escapes_special_characters() -> None:
    s = Settings(env="test", db_password="p@ss/w:rd?#", db_ssl_mode="disable")
    url = s.database_url()
    assert url.password == "p@ss/w:rd?#"
    assert url.host == "localhost"


def test_dev_defaults_do_not_require_secrets() -> None:
    assert Settings(env="dev").env == "dev"


def _keys(**kids: bytes) -> str:
    return json.dumps({k: base64.urlsafe_b64encode(v).decode() for k, v in kids.items()})


@pytest.mark.parametrize(
    ("override", "fragment"),
    [
        ({"jwt_signing_keys": "not-json"}, "JSON object"),
        ({"jwt_signing_keys": "[]"}, "non-empty JSON object"),
        ({"jwt_signing_keys": _keys(k1=b"short")}, "at least 32 bytes"),
        ({"jwt_signing_keys": _keys(**{"bad kid!": b"k" * 32})}, "invalid kid"),
        ({"jwt_signing_keys": _keys(a=b"a" * 32, b=b"b" * 32)}, "jwt_active_kid"),
        ({"jwt_signing_keys": _keys(a=b"a" * 32), "jwt_active_kid": "zz"}, "jwt_active_kid"),
        ({"identifier_hash_key": "too-short"}, "identifier_hash_key"),
        ({"refresh_token_ttl_s": 7200, "session_absolute_ttl_s": 3600}, "session_absolute"),
    ],
)
def test_invalid_crypto_material_rejected_in_any_env(
    override: dict[str, Any], fragment: str
) -> None:
    with pytest.raises(ValidationError) as exc:
        Settings(env="test", **override)
    assert fragment in str(exc.value)


def test_keyring_rotation_signs_with_active_kid() -> None:
    s = Settings(
        env="test", jwt_signing_keys=_keys(old=b"o" * 32, new=b"n" * 32), jwt_active_kid="new"
    )
    assert s.jwt_signing_kid == "new"
    assert set(s.jwt_keyring) == {"old", "new"}


def test_dev_generates_ephemeral_keys_but_prod_never_does() -> None:
    dev = Settings(env="dev")
    assert dev.jwt_signing_kid == "ephemeral" and len(dev.identifier_key) == 32
    with pytest.raises(ValidationError):
        Settings(**{**SECURE_PROD, "jwt_signing_keys": None})


def test_key_material_not_in_repr() -> None:
    s = Settings(**SECURE_PROD)
    assert "iiii" not in repr(s)
    assert base64.urlsafe_b64encode(b"k" * 32).decode() not in repr(s)


@pytest.mark.parametrize(
    "cls", [Settings, BrokerSettings, IngestionSettings, IndexerSettings, IndexAdminSettings]
)
def test_every_service_reads_its_environment(
    cls: type[ServiceSettings], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A base class with its own model_config would silently drop the prefix and the secrets."""
    monkeypatch.setenv("PATRAMIQ_DB_HOST", "db.internal")
    monkeypatch.setenv("DB_HOST", "wrong")
    assert cls().db_host == "db.internal"
    assert cls.model_config["env_prefix"] == "PATRAMIQ_"
    assert cls.model_config["frozen"] and cls.model_config["hide_input_in_errors"]
    assert cls.model_config["extra"] == "ignore"


INDEXER: dict[str, Any] = {
    "env": "prod",
    "db_password": "x",
    "db_ssl_root_cert": "/etc/ca.crt",
    "qdrant_url": "https://qdrant.internal:6333",
    "qdrant_api_key": qdrant_token(
        {"access": [{"collection": "c", "access": "rw"}], "exp": 4_000_000_000}
    ),
}


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({}, None),
        ({"qdrant_api_key": READ_TOKEN}, "read-write collection token"),
        ({"qdrant_api_key": "admin-key"}, "read-write collection token"),
        ({"embedding_provider": "fake"}, "embedding_provider"),
        ({"qdrant_url": "http://qdrant:6333"}, "https"),
        ({"db_user": "patramiq_migrator"}, "db_user"),
        ({"embedding_model": "unknown"}, "catalog"),
    ],
)
def test_indexer_refuses_insecure_production(change: dict[str, Any], problem: str | None) -> None:
    if problem is None:
        IndexerSettings(**INDEXER)
        return
    with pytest.raises(ValidationError, match=problem) as e:
        IndexerSettings(**{**INDEXER, **change})
    assert "admin-key" not in str(e.value)
