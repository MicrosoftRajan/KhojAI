"""One request to the Patram gateway over its Unix socket.

Protocol: one JSON line ``{"op", "size", "max_tokens"}`` and ``size`` bytes -> one JSON object.
``status`` is ``ok`` or a short fixed code. The gateway never passes on a provider's message.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

Operation = Literal["page", "answer", "check"]
MAX_REPLY = 4 * 1024 * 1024


class PatramError(Exception):
    """``code`` is one of the gateway's fixed words. ``used``: tokens may have been spent."""

    def __init__(self, code: str, *, used: bool) -> None:
        super().__init__(code)
        self.code = code
        self.used = used


@dataclass(frozen=True)
class Completion:
    text: str = field(repr=False)
    complete: bool  # False: cut off at the token limit
    input_tokens: int
    output_tokens: int


# The request was turned down before the model ran.
_UNUSED = {"refused", "busy", "rate_limited", "budget", "rejected", "misconfigured"}


async def _exchange(socket_path: Path, op: Operation, body: bytes, max_tokens: int) -> bytes:
    reader, writer = await asyncio.open_unix_connection(str(socket_path))
    try:
        head = {"op": op, "size": len(body), "max_tokens": max_tokens}
        writer.write(json.dumps(head).encode() + b"\n" + body)
        await writer.drain()
        chunks, size = [], 0
        while chunk := await reader.read(1 << 16):
            size += len(chunk)
            if size > MAX_REPLY:
                raise PatramError("invalid_reply", used=True)
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        writer.close()


async def call(
    socket_path: Path, op: Operation, body: bytes = b"", *, max_tokens: int = 1, timeout_s: float
) -> Completion:
    """Raises ``PatramError``."""
    try:
        async with asyncio.timeout(timeout_s):
            raw = await _exchange(socket_path, op, body, max_tokens)
    except TimeoutError:
        raise PatramError("timeout", used=True) from None
    except OSError:
        raise PatramError("unavailable", used=False) from None
    try:
        reply = json.loads(raw)
        status = str(reply["status"])
        if status == "ok":
            return Completion(
                str(reply["text"]),
                bool(reply["complete"]),
                int(reply["input_tokens"]),
                int(reply["output_tokens"]),
            )
    except (ValueError, KeyError, TypeError):
        raise PatramError("invalid_reply", used=True) from None
    raise PatramError(status, used=status not in _UNUSED)
