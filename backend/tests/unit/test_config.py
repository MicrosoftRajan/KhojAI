from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from app.config import Settings

SECURE_PROD: dict[str, Any] = {
    "env": "prod",
    "trusted_hosts": ["api.example.com"],
    "cors_allowed_origins": ["https://app.example.com"],
    "db_ssl_mode": "verify-full",
    "db_ssl_root_cert": Path("/run/secrets/db_ca.crt"),
    "db_user": "patramiq_app",
    "db_password": "a-strong-password",
    "qdrant_url": "https://qdrant.internal:6333",
    "qdrant_api_key": "qdrant-key-value",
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
        ({"qdrant_url": "http://qdrant:6333"}, "qdrant_url"),
        ({"log_level": "DEBUG"}, "log_level"),
    ],
)
def test_prod_rejects_insecure_settings(override: dict[str, Any], expected_fragment: str) -> None:
    with pytest.raises(ValidationError) as exc:
        Settings(**{**SECURE_PROD, **override})
    assert expected_fragment in str(exc.value)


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
    assert "qdrant-key-value" not in text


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
