from __future__ import annotations

import json
import logging

import asyncpg
import pytest
from pydantic import TypeAdapter, ValidationError
from sqlalchemy.exc import DBAPIError

from app.core.logging import JsonFormatter, redact, request_id_ctx
from app.schemas.extraction import TableData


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


def _format_raised(exc: BaseException, cause: BaseException | None = None) -> dict[str, object]:
    try:
        raise exc from cause
    except BaseException as e:
        return _format(
            logging.LogRecord("t", logging.ERROR, __file__, 1, "err", None, (type(e), e, None))
        )


def test_database_errors_are_logged_without_the_rejected_row() -> None:
    driver = asyncpg.CheckViolationError("new row violates check constraint")
    driver.detail = "Failing row contains (CANARY अवकाश)."
    driver.constraint_name = "ck_document_elements_size"
    assert "CANARY" in str(driver)  # positive control: the leak is real
    wrapped = DBAPIError("INSERT ...", None, driver)
    out = str(_format_raised(RuntimeError("saving failed"), wrapped)["exc"])
    out += str(_format_raised(wrapped, driver)["exc"])
    assert "CANARY" not in out
    assert "sqlstate=23514" in out and "ck_document_elements_size" in out
    assert "RuntimeError: saving failed" in out  # other messages are kept


def test_validation_errors_are_logged_without_input_or_unexpected_keys() -> None:
    # Built first: a traceback shows source lines, so the call itself must not name the canary.
    data = {"columns": ["CANARY1", 5], "CANARY2": 1}
    with pytest.raises(ValidationError) as exc:
        TypeAdapter(TableData).validate_python(data)
    out = str(_format_raised(exc.value)["exc"])
    assert "CANARY" not in out
    assert "extra_forbidden" in out and "missing" in out


def test_exception_groups_and_cycles_are_formatted_safely() -> None:
    driver = asyncpg.NotNullViolationError("null value")
    driver.detail = "Failing row contains (CANARY)."
    loop = ValueError("outer")
    loop.__context__ = driver
    driver.__context__ = loop
    out = str(_format_raised(ExceptionGroup("tasks", [loop]))["exc"])
    assert "CANARY" not in out and "23502" in out and "outer" in out
