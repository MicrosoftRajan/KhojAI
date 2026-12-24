"""Real driver errors, as raised by real Postgres, must not carry document text into our logs."""

from __future__ import annotations

import json
import logging
import sys
import traceback
import uuid
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.logging import JsonFormatter

pytestmark = pytest.mark.integration

INSERT = "INSERT INTO document_elements (id, text) VALUES (:id, :text)"


@pytest.mark.parametrize(
    "bad",
    [
        {"id": uuid.uuid4(), "text": "CANARY अवकाश"},  # server: DETAIL quotes the row
        {"id": uuid.uuid4(), "text": ["CANARY"]},  # driver: message quotes the argument
        {"id": uuid.uuid4(), "text": "CANARY\x00"},  # not encodable
    ],
)
async def test_database_errors_do_not_log_content(
    migrator_engine: AsyncEngine, bad: dict[str, Any]
) -> None:
    with pytest.raises(DBAPIError) as raised:
        async with migrator_engine.begin() as conn:
            await conn.execute(text(INSERT), bad)
    if "\x00" not in bad["text"]:
        # Positive control: a standard traceback quotes it, in the chained driver error.
        assert "CANARY" in "".join(traceback.format_exception(raised.value))
    try:
        raise raised.value
    except DBAPIError:
        record = logging.LogRecord("t", logging.ERROR, __file__, 1, "e", None, sys.exc_info())
    line = JsonFormatter().format(record)
    assert "CANARY" not in line
    assert "details withheld" in json.loads(line)["exc"]
