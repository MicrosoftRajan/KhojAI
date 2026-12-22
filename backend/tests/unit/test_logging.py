from __future__ import annotations

import json
import logging

from app.core.logging import JsonFormatter, redact, request_id_ctx


def _format(record: logging.LogRecord) -> dict[str, object]:
    return json.loads(JsonFormatter().format(record))  # type: ignore[no-any-return]


def _record(msg: str, **extra: object) -> logging.LogRecord:
    rec = logging.LogRecord("t", logging.INFO, __file__, 1, msg, None, None)
    for k, v in extra.items():
        setattr(rec, k, v)
    return rec


def test_sensitive_keys_are_redacted() -> None:
    out = redact(
        {
            "password": "x",
            "api_key": "y",
            "Authorization": "z",
            "nested": {"token": "t"},
            "document_id": "keep",
        }
    )
    assert out == {
        "password": "[REDACTED]",
        "api_key": "[REDACTED]",
        "Authorization": "[REDACTED]",
        "nested": {"token": "[REDACTED]"},
        "document_id": "keep",
    }


def test_sensitive_values_are_redacted_in_messages() -> None:
    # Synthetic, unsigned test token: not a credential.
    jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abc123signature"  # gitleaks:allow
    samples = [
        "Bearer abc.def.ghi",
        jwt,
        "sk-ant-api03-ABCDEFGHIJKLMNOPQRSTUV",
        "hf_ABCDEFGHIJKLMNOPQRSTUV",
        "postgresql+asyncpg://user:pw@db:5432/x",
    ]
    for s in samples:
        assert "[REDACTED]" in redact(f"value={s}")
        assert s not in redact(f"value={s}")


def test_formatter_emits_json_with_request_id_and_redacted_extra() -> None:
    token = request_id_ctx.set("rid-123")
    try:
        out = _format(_record("hello", secret="s3cr3t", status=200))
    finally:
        request_id_ctx.reset(token)
    assert out["msg"] == "hello"
    assert out["request_id"] == "rid-123"
    assert out["secret"] == "[REDACTED]"
    assert out["status"] == 200


def test_formatter_redacts_exception_text() -> None:
    try:
        raise ValueError("conn postgresql://u:pw@h/db failed")
    except ValueError:
        import sys

        rec = logging.LogRecord("t", logging.ERROR, __file__, 1, "err", None, sys.exc_info())
    out = _format(rec)
    assert "pw@" not in str(out["exc"])
    assert out["exc_type"] == "ValueError"
