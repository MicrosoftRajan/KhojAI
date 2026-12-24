"""Worker side of the storage broker: a live lease token in, one open read-only file out.

The worker has no storage mount. It never learns a path or storage key.
"""

from __future__ import annotations

import contextlib
import json
import os
import socket
from pathlib import Path

from anyio import to_thread

MAX_REPLY = 200


class InputUnavailableError(Exception):
    """``code`` is safe to store and log."""

    def __init__(self, code: str, *, retryable: bool) -> None:
        super().__init__(code)
        self.code = code
        self.retryable = retryable


_ERRORS = {
    "missing": ("input_missing", False),
    "changed": ("input_changed", False),  # size or SHA-256 differ from the upload
    "no_lease": ("lease_lost", True),
}


def _exchange(token: str, socket_path: Path, timeout_s: float) -> int:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(timeout_s)
        conn.connect(str(socket_path))
        conn.sendall(token.encode("ascii") + b"\n")
        reply, fds, _, _ = socket.recv_fds(conn, MAX_REPLY, 2)
    try:
        answer = json.loads(reply)
        status = answer.get("status") if isinstance(answer, dict) else None
        if status == "ok" and len(fds) == 1:
            return fds.pop()
        code, retryable = _ERRORS.get(str(status), ("storage_unavailable", True))
        raise InputUnavailableError(code, retryable=retryable)
    except ValueError:
        raise InputUnavailableError("storage_unavailable", retryable=True) from None
    finally:
        for fd in fds:
            with contextlib.suppress(OSError):
                os.close(fd)


async def open_input(token: str, *, socket_path: Path, timeout_s: float = 60) -> int:
    """Descriptor of the leased document, checked against its recorded hash. The caller closes
    it. It stays readable after the lease ends, so stop using it when the lease is lost."""
    try:
        return await to_thread.run_sync(_exchange, token, socket_path, timeout_s)
    except OSError:  # includes TimeoutError and a missing socket
        raise InputUnavailableError("storage_unavailable", retryable=True) from None
