"""Supervisor of the isolated PDF probe container. Runs alone in an image that has no
application code, secrets, document storage or network (see infrastructure/docker-compose.yml).

Protocol, one request per connection on a Unix socket:
  b"P" + exactly one descriptor (SCM_RIGHTS)  ->  one JSON line {"status": ..., "pages"?: n}
  b"H"                                        ->  {"status": "healthy"}

The caller passes an already-open, read-only descriptor, so this container never sees a path
or any other document. The supervisor never parses PDFs: each one goes to a new
``pdf_probe.py`` process whose limits are fixed here and cannot be influenced by the caller.
Standard library only.
"""

from __future__ import annotations

import contextlib
import ctypes
import fcntl
import json
import os
import select
import socket
import stat
import struct
import subprocess  # nosec B404
import sys
import threading
import time
from pathlib import Path

PROBE_SCRIPT = Path(__file__).with_name("pdf_probe.py")
MAX_REPLY = 4096
_SO_PEERCRED = 17  # Linux
_PR_SET_DUMPABLE = 4
_CHILD_STATUSES = {"ok", "encrypted", "malformed"}


def _env_int(name: str, default: int, low: int, high: int) -> int:
    value = int(os.environ.get(name, default))
    if not low <= value <= high:
        raise SystemExit(f"{name} must be between {low} and {high}")
    return value


class Supervisor:
    name = "pdf probe"

    def __init__(self) -> None:
        self.socket_path = os.environ.get("PROBE_SOCKET", "/run/patramiq-probe/probe.sock")
        self.client_uid = _env_int("PROBE_CLIENT_UID", 10001, 1, 2**31 - 1)
        self.memory_mb = _env_int("PROBE_MEMORY_MB", 256, 64, 4096)
        self.cpu_s = _env_int("PROBE_CPU_S", 10, 1, 120)
        self.timeout_s = _env_int("PROBE_TIMEOUT_S", 20, 1, 120)
        self.queue_s = _env_int("PROBE_QUEUE_S", 10, 1, 120)
        self.max_bytes = _env_int("PROBE_MAX_BYTES", 50 * 1024 * 1024, 1024, 1024**3)
        concurrency = _env_int("PROBE_CONCURRENCY", 2, 1, 16)
        self._running = threading.BoundedSemaphore(concurrency)
        self._connections = threading.BoundedSemaphore(concurrency * 4)

    def serve(self) -> None:
        # Same-uid children must not be able to inspect or attach to this process.
        if ctypes.CDLL(None).prctl(_PR_SET_DUMPABLE, 0, 0, 0, 0) != 0:
            raise SystemExit("cannot disable dumpability")
        with contextlib.suppress(FileNotFoundError):
            os.unlink(self.socket_path)
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(self.socket_path)
        # The directory is setgid to the API's group; everyone else gets nothing.
        os.chmod(self.socket_path, 0o660)  # nosec B103
        server.listen(16)
        print(f"{self.name} ready", flush=True)
        while True:
            conn, _ = server.accept()
            if not self._connections.acquire(blocking=False):
                conn.close()  # saturated: the client treats this as unavailable
                continue
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _handle(self, conn: socket.socket) -> None:
        fds: list[int] = []
        try:
            with conn:
                conn.settimeout(5)
                creds = conn.getsockopt(socket.SOL_SOCKET, _SO_PEERCRED, 12)
                uid = struct.unpack("3i", creds)[1]
                if uid not in (self.client_uid, os.getuid()):
                    return
                message, fds, flags, _ = socket.recv_fds(conn, 1, 2)
                if message == b"H" and not fds:
                    reply: dict[str, object] = {"status": "healthy"}
                elif (
                    message != b"P"
                    or uid != self.client_uid
                    or len(fds) != 1
                    or flags & socket.MSG_CTRUNC
                    or not self._acceptable(fds[0])
                ):
                    reply = {"status": "refused"}
                elif not self._running.acquire(timeout=self.queue_s):
                    reply = {"status": "busy"}
                else:
                    try:
                        reply = self._probe(fds[0])
                    finally:
                        self._running.release()
                conn.sendall(json.dumps(reply).encode() + b"\n")
        except OSError as exc:
            print(f"pdf probe connection error: {type(exc).__name__}", flush=True)
        finally:
            for fd in fds:
                with contextlib.suppress(OSError):
                    os.close(fd)
            self._connections.release()

    def _acceptable(self, fd: int) -> bool:
        st = os.fstat(fd)
        read_only = fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE == os.O_RDONLY
        return stat.S_ISREG(st.st_mode) and read_only and 0 < st.st_size <= self.max_bytes

    def _probe(self, fd: int) -> dict[str, object]:
        deadline = time.monotonic() + self.timeout_s
        proc = subprocess.Popen(  # noqa: S603  # nosec B603
            [
                sys.executable,
                "-I",
                str(PROBE_SCRIPT),
                str(self.memory_mb),
                str(self.cpu_s),
                "strict",
            ],
            stdin=fd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env={},
            cwd="/",
            start_new_session=True,
        )
        out = b""
        try:
            if proc.stdout is None:
                return {"status": "failed"}
            while len(out) <= MAX_REPLY:
                left = deadline - time.monotonic()
                if left <= 0 or not select.select([proc.stdout], [], [], left)[0]:
                    return {"status": "timeout"}
                chunk = os.read(proc.stdout.fileno(), MAX_REPLY)
                if not chunk:
                    break
                out += chunk
            else:
                return {"status": "failed"}  # flooding instead of one short line
            try:
                proc.wait(timeout=max(0.0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                return {"status": "timeout"}
        finally:
            proc.kill()  # no-op once reaped; the child cannot fork, so there is no tree
            proc.wait()
            if proc.stdout is not None:
                proc.stdout.close()
        if proc.returncode != 0:
            print(f"pdf probe child exit={proc.returncode}", flush=True)
            return {"status": "failed"}
        return self._sanitise(out)

    @staticmethod
    def _sanitise(out: bytes) -> dict[str, object]:
        """The child handled hostile input: rebuild its answer instead of forwarding it."""
        try:
            result = json.loads(out)
        except ValueError:
            return {"status": "failed"}
        status = result.get("status") if isinstance(result, dict) else None
        if not isinstance(status, str) or status not in _CHILD_STATUSES:
            return {"status": "failed"}
        if status != "ok":
            return {"status": status}
        pages = result.get("pages")
        if type(pages) is not int or not 0 <= pages < 2**31:
            return {"status": "failed"}
        return {"status": "ok", "pages": pages}


def healthcheck() -> int:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(3)
        s.connect(os.environ.get("PROBE_SOCKET", "/run/patramiq-probe/probe.sock"))
        s.sendall(b"H")
        return 0 if s.recv(64) == b'{"status": "healthy"}\n' else 1


if __name__ == "__main__":
    if sys.argv[1:] == ["--healthcheck"]:
        raise SystemExit(healthcheck())
    Supervisor().serve()
