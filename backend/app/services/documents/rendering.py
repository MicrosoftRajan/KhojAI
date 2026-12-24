"""Client of the isolated page renderer (``pdf_render_server.py``), for the ingestion worker.

Takes an already-open read-only descriptor, never a path, so the caller needs no access to
document storage. The service handled hostile input, so its reply is untrusted. There is no
local fallback: a PDF is never rendered in the calling process.
"""

from __future__ import annotations

import json
import socket
import struct
import time
from dataclasses import dataclass
from pathlib import Path

from anyio import to_thread

# Upper bounds this side accepts; the service's own limits may be lower, never higher.
MAX_SIDE = 2500
MAX_PIXELS = 6_000_000
_MAX_HEADER = 512
_FIELDS = ("width", "height", "substituted_fonts", "unreadable_images", "bytes")
_PNG_START = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"

# service status -> (error code, worth retrying)
_ERRORS = {
    "encrypted": ("pdf_encrypted", False),
    "malformed": ("pdf_malformed", False),
    "no_page": ("page_missing", False),
    "failed": ("render_failed", False),
    "timeout": ("render_timeout", False),
    "busy": ("renderer_unavailable", True),
    "refused": ("renderer_unavailable", True),
}


@dataclass(frozen=True, slots=True)
class RenderedPage:
    png: bytes
    width: int
    height: int
    # Fonts missing from the PDF, other than the standard ones. Above 0 the image may show
    # wrong, misplaced or absent characters, so its text must not be trusted silently.
    substituted_fonts: int
    # Images that could not be decoded (corrupt or too large). Above 0 the page has a hole:
    # a blank result does not mean a blank page.
    unreadable_images: int


class PageRenderError(Exception):
    """``code`` is safe to store and log. ``retryable``: the service, not the PDF, is at fault."""

    def __init__(self, code: str, *, retryable: bool) -> None:
        super().__init__(code)
        self.code = code
        self.retryable = retryable


def _invalid() -> PageRenderError:
    return PageRenderError("render_failed", retryable=False)


def _header(line: bytes) -> tuple[int, int, int, int, int]:
    """``_FIELDS`` of a plausible success reply."""
    try:
        reply = json.loads(line)
    except ValueError:
        raise _invalid() from None
    status = reply.get("status") if isinstance(reply, dict) else None
    if status != "ok":
        code, retryable = _ERRORS.get(str(status), ("render_failed", False))
        raise PageRenderError(code, retryable=retryable)
    values = [reply.get(k) for k in _FIELDS]
    if not all(type(v) is int and v >= 0 for v in values):
        raise _invalid()
    width, height, fonts, images, size = values
    if not (
        1 <= width <= MAX_SIDE
        and 1 <= height <= MAX_SIDE
        and width * height <= MAX_PIXELS
        # Incompressible pixels: raw size plus filter bytes and a little framing.
        and 0 < size <= (width * 3 + 1) * height * 1.001 + 1024
    ):
        raise _invalid()
    return width, height, fonts, images, size


def _exchange(fd: int, page_number: int, socket_path: Path, timeout_s: float) -> RenderedPage:
    deadline = time.monotonic() + timeout_s
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:

        def receive(size: int) -> bytes:
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError
            conn.settimeout(left)
            return conn.recv(size)

        conn.settimeout(timeout_s)
        conn.connect(str(socket_path))
        socket.send_fds(conn, [struct.pack(">cI", b"R", page_number)], [fd])
        buffer = bytearray()
        while b"\n" not in buffer:
            chunk = receive(4096)
            if not chunk and not buffer:
                raise ConnectionError  # saturated, or not the expected client
            buffer += chunk
            if not chunk or (b"\n" not in buffer and len(buffer) > _MAX_HEADER):
                raise _invalid()
        line, _, rest = bytes(buffer).partition(b"\n")
        width, height, fonts, images, size = _header(line)
        image = bytearray(rest)
        while len(image) <= size:
            chunk = receive(1 << 20)
            if not chunk:
                break
            image += chunk
    start = _PNG_START + struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    if len(image) != size or not image.startswith(start):
        raise _invalid()
    return RenderedPage(bytes(image), width, height, fonts, images)


async def render_page(
    fd: int, page_number: int, *, socket_path: Path, timeout_s: float
) -> RenderedPage:
    """Render one page (1-based) in the isolated container. ``fd`` stays open and is the
    caller's to close. ``timeout_s`` must cover the service's queue and render time."""
    if not 1 <= page_number <= 0xFFFFFFFF:
        raise PageRenderError("page_missing", retryable=False)
    try:
        return await to_thread.run_sync(_exchange, fd, page_number, socket_path, timeout_s)
    except OSError:  # includes TimeoutError, missing socket, refused or reset connection
        raise PageRenderError("renderer_unavailable", retryable=True) from None
