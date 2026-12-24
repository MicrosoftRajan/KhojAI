"""Structured JSON logging with request correlation and secret redaction.

Policy: log events and identifiers, never credentials, tokens, prompts, questions or
document text. Redaction is a safety net, not a licence to log sensitive values. Database and
validation errors are logged without their message, because it quotes the rejected data.
"""

from __future__ import annotations

import json
import logging
import re
import sys
import traceback
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

from pydantic import ValidationError
from sqlalchemy.exc import StatementError

request_id_ctx: ContextVar[str | None] = ContextVar("request_id", default=None)

_REDACTED = "[REDACTED]"
_SENSITIVE_KEY = re.compile(
    r"(pass(word)?|secret|token|api[_-]?key|authorization|cookie|session|credential|private)",
    re.IGNORECASE,
)
# Value patterns that look like credentials even when the key name is innocuous.
_SENSITIVE_VALUE = re.compile(
    r"(Bearer\s+[A-Za-z0-9._~+/=-]+"  # bearer tokens
    r"|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]*"  # JWTs
    r"|sk-[A-Za-z0-9_-]{16,}"  # provider API keys
    r"|hf_[A-Za-z0-9]{16,}"  # Hugging Face tokens
    r"|postgres(ql)?(\+\w+)?://[^\s@]+@)",  # DSNs with credentials
)

# Attributes present on every LogRecord; anything else came from `extra=`.
# `color_message` is uvicorn's ANSI-coloured duplicate of `msg`.
_STD_ATTRS = frozenset(vars(logging.LogRecord("", 0, "", 0, "", None, None))) | {
    "message",
    "color_message",
}


def redact(value: Any, key: str | None = None) -> Any:
    if key is not None and _SENSITIVE_KEY.search(key):
        return _REDACTED
    if isinstance(value, dict):
        return {k: redact(v, str(k)) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [redact(v) for v in value]
    if isinstance(value, str):
        return _SENSITIVE_VALUE.sub(_REDACTED, value)
    return value


# Driver errors quote the rejected row or argument, which may be document text.
_DRIVER_MODULES = ("asyncpg.", "sqlalchemy.dialects.")


def _describe(exc: BaseException) -> str:
    """``type: message``, without the message where a library puts input values in it."""
    cls = type(exc)
    name = f"{cls.__module__}.{cls.__qualname__}"
    if isinstance(exc, ValidationError):
        # Not the field path either: an unexpected key in it comes from the input.
        errors = exc.errors(include_input=False, include_context=False, include_url=False)
        return f"{name}: {exc.title}: {', '.join(sorted({e['type'] for e in errors}))}"
    if isinstance(exc, StatementError) or cls.__module__.startswith(_DRIVER_MODULES):
        found = {k: getattr(exc, k, None) for k in ("sqlstate", "table_name", "constraint_name")}
        facts = " ".join(f"{k}={v}" for k, v in found.items() if isinstance(v, str))
        return f"{name}: [details withheld] {facts}".rstrip()
    return f"{name}: {exc}"


def _format_exception(exc: BaseException) -> str:
    """Traceback of the whole chain, oldest first, using ``_describe`` for every exception."""
    chain: list[BaseException] = []
    queue: list[BaseException | None] = [exc]
    while queue and len(chain) < 20:
        current = queue.pop(0)
        if current is None or any(current is seen for seen in chain):
            continue
        chain.append(current)
        queue.append(
            current.__cause__ or (None if current.__suppress_context__ else current.__context__)
        )
        if isinstance(current, BaseExceptionGroup):
            queue.extend(current.exceptions)
    return "\n".join(
        "".join(traceback.format_tb(e.__traceback__)) + _describe(e) for e in reversed(chain)
    )


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "msg": redact(record.getMessage()),
        }
        rid = request_id_ctx.get()
        if rid:
            payload["request_id"] = rid
        for key, val in record.__dict__.items():
            if key not in _STD_ATTRS and not key.startswith("_"):
                payload[key] = redact(val, key)
        if record.exc_info:
            # Exception type + redacted traceback, server-side only; never sent to clients.
            payload["exc_type"] = record.exc_info[0].__name__ if record.exc_info[0] else None
            if record.exc_info[1] is not None:
                payload["exc"] = redact(_format_exception(record.exc_info[1]))
        return json.dumps(payload, ensure_ascii=False, default=str)


def configure_logging(level: str) -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
    # Python warnings (e.g. library security warnings) go through the JSON formatter too.
    logging.captureWarnings(True)
    # Route uvicorn through our formatter; its own access log would include query strings.
    for name in ("uvicorn", "uvicorn.error"):
        lg = logging.getLogger(name)
        lg.handlers[:] = []
        lg.propagate = True
    logging.getLogger("uvicorn.access").disabled = True
    # Third-party HTTP clients can log full URLs/headers at DEBUG.
    for noisy in ("httpx", "httpx2", "httpcore", "httpcore2", "anthropic", "asyncio"):
        logging.getLogger(noisy).setLevel(max(logging.WARNING, root.level))
