"""Supervisor of the isolated page renderer container (Dockerfile target ``pdf-render``).
Like the PDF probe it has no application code, secrets, document storage or network.

Protocol, one request per connection on a Unix socket:
  b"R" + page number (uint32, big endian) + exactly one read-only descriptor (SCM_RIGHTS)
      ->  one JSON line; for {"status": "ok", ...} followed by exactly ``bytes`` bytes of PNG
  b"H"  ->  {"status": "healthy"}

Every page is rendered by a new ``pdf_render.py`` process with limits fixed here. That process
returns raw pixels; this one, which never touches the PDF, checks them and encodes the PNG.
Standard library only.
"""

from __future__ import annotations

import contextlib
import json
import os
import select
import socket
import struct
import subprocess  # nosec B404
import sys
import threading
import time
import zlib
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING or __package__:
    from app.services.documents import pdf_probe_server as base
    from app.services.documents import pdf_render
else:  # run as a script with -I: the script's own (root-owned, read-only) folder only
    sys.path.insert(0, str(Path(__file__).parent))
    import pdf_probe_server as base
    import pdf_render

RENDER_SCRIPT = Path(__file__).with_name("pdf_render.py")
DEFAULT_SOCKET = "/run/patramiq-render/render.sock"
_REQUEST = struct.Struct(">cI")
_FAILURES = {
    pdf_render.ENCRYPTED: "encrypted",
    pdf_render.MALFORMED: "malformed",
    pdf_render.NO_PAGE: "no_page",
}
Reply = tuple[dict[str, object], bytes]


def _chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def encode_png(width: int, height: int, rgb: memoryview) -> bytes:
    """8-bit RGB, no metadata: the same pixels always give the same file."""
    packer, body = zlib.compressobj(6), []
    for y in range(height):
        body.append(packer.compress(b"\0"))
        body.append(packer.compress(rgb[y * width * 3 : (y + 1) * width * 3]))
    body.append(packer.flush())
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + _chunk(b"IDAT", b"".join(body))
        + _chunk(b"IEND", b"")
    )


class RenderSupervisor(base.Supervisor):
    """Reuses the probe's socket setup and descriptor checks; the rest is page rendering."""

    name = "pdf render"

    def __init__(self) -> None:
        self.socket_path = os.environ.get("RENDER_SOCKET", DEFAULT_SOCKET)
        self.client_uid = base._env_int("RENDER_CLIENT_UID", 10001, 1, 2**31 - 1)
        self.memory_mb = base._env_int("RENDER_MEMORY_MB", 512, 128, 4096)
        self.cpu_s = base._env_int("RENDER_CPU_S", 30, 1, 300)
        self.timeout_s = base._env_int("RENDER_TIMEOUT_S", 30, 1, 300)
        self.queue_s = base._env_int("RENDER_QUEUE_S", 30, 1, 300)
        self.max_bytes = base._env_int("RENDER_MAX_BYTES", 50 * 1024 * 1024, 1024, 1024**3)
        self.dpi = base._env_int("RENDER_DPI", 200, 36, 600)
        self.max_pixels = base._env_int("RENDER_MAX_PIXELS", 6_000_000, 10_000, 50_000_000)
        self.max_side = base._env_int("RENDER_MAX_SIDE", 2500, 100, 20_000)
        concurrency = base._env_int("RENDER_CONCURRENCY", 2, 1, 16)
        self._running = threading.BoundedSemaphore(concurrency)
        self._connections = threading.BoundedSemaphore(concurrency * 4)

    def _handle(self, conn: socket.socket) -> None:
        fds: list[int] = []
        try:
            with conn:
                conn.settimeout(5)
                creds = conn.getsockopt(socket.SOL_SOCKET, base._SO_PEERCRED, 12)
                uid = struct.unpack("3i", creds)[1]
                if uid not in (self.client_uid, os.getuid()):
                    return
                message, fds, flags, _ = socket.recv_fds(conn, _REQUEST.size + 1, 2)
                if message == b"H" and not fds:
                    self._send(conn, {"status": "healthy"})
                elif (
                    len(message) != _REQUEST.size
                    or message[:1] != b"R"
                    or uid != self.client_uid
                    or len(fds) != 1
                    or flags & socket.MSG_CTRUNC
                    or not self._acceptable(fds[0])
                ):
                    self._send(conn, {"status": "refused"})
                elif not self._running.acquire(timeout=self.queue_s):
                    self._send(conn, {"status": "busy"})
                else:
                    # The slot is held until the image is sent, so at most ``concurrency``
                    # images are in memory whatever the clients do.
                    try:
                        self._send(conn, *self._render(fds[0], _REQUEST.unpack(message)[1]))
                    finally:
                        self._running.release()
        except OSError as exc:
            print(f"pdf render connection error: {type(exc).__name__}", flush=True)
        finally:
            for fd in fds:
                with contextlib.suppress(OSError):
                    os.close(fd)
            self._connections.release()

    @staticmethod
    def _send(conn: socket.socket, reply: dict[str, object], image: bytes = b"") -> None:
        conn.settimeout(10)
        conn.sendall(json.dumps(reply).encode() + b"\n")
        conn.sendall(image)

    def _render(self, fd: int, page: int) -> Reply:
        deadline = time.monotonic() + self.timeout_s
        limits = (page, self.memory_mb, self.cpu_s, self.max_pixels, self.max_side, self.dpi)
        proc = subprocess.Popen(  # noqa: S603  # nosec B603
            [sys.executable, "-I", str(RENDER_SCRIPT), *(str(v) for v in limits)],
            stdin=fd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env={},
            cwd="/",
            start_new_session=True,
        )
        out, most = bytearray(), pdf_render.HEADER.size + self.max_pixels * 3
        try:
            if proc.stdout is None:
                return {"status": "failed"}, b""
            while len(out) <= most:
                left = deadline - time.monotonic()
                if left <= 0 or not select.select([proc.stdout], [], [], left)[0]:
                    return {"status": "timeout"}, b""
                chunk = os.read(proc.stdout.fileno(), 1 << 20)
                if not chunk:
                    break
                out += chunk
            else:
                return {"status": "failed"}, b""  # flooding instead of one image
            try:
                proc.wait(timeout=max(0.0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                return {"status": "timeout"}, b""
        finally:
            proc.kill()  # no-op once reaped; the child cannot fork, so there is no tree
            proc.wait()
            if proc.stdout is not None:
                proc.stdout.close()
        if proc.returncode != 0:
            print(f"pdf render child exit={proc.returncode}", flush=True)
            return {"status": "failed"}, b""
        return self.build_reply(out)

    def build_reply(self, out: bytes | bytearray) -> Reply:
        """The child handled hostile input: check every field, then build the PNG here."""
        header = pdf_render.HEADER
        if len(out) < header.size:
            return {"status": "failed"}, b""
        status, width, height, fonts, images = header.unpack_from(out)
        if status in _FAILURES and len(out) == header.size:
            return {"status": _FAILURES[status]}, b""
        if (
            status != pdf_render.OK
            or not 1 <= width <= self.max_side
            or not 1 <= height <= self.max_side
            or width * height > self.max_pixels
            or len(out) != header.size + width * height * 3
        ):
            return {"status": "failed"}, b""
        png = encode_png(width, height, memoryview(out)[header.size :])
        return {
            "status": "ok",
            "width": width,
            "height": height,
            "substituted_fonts": fonts,
            "unreadable_images": images,
            "bytes": len(png),
        }, png


def healthcheck() -> int:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(3)
        s.connect(os.environ.get("RENDER_SOCKET", DEFAULT_SOCKET))
        s.sendall(b"H")
        return 0 if s.recv(64) == b'{"status": "healthy"}\n' else 1


if __name__ == "__main__":
    if sys.argv[1:] == ["--healthcheck"]:
        raise SystemExit(healthcheck())
    RenderSupervisor().serve()
