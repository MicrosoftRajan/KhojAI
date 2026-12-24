"""Storage broker: hands the ingestion worker the one file its live lease covers.

The worker parses hostile content and talks to an external model, so it gets no document
storage. This process has read-only storage and may ask the database exactly one question:
which file does this lease token cover?

Protocol on a Unix socket: ``<lease token>\\n`` -> one JSON line, with one read-only descriptor
(SCM_RIGHTS) when the status is ``ok``. ``H\\n`` -> ``{"status": "healthy"}``.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import re
import signal
import socket
import struct
import sys

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.logging import configure_logging
from app.db.session import create_engine
from app.services.storage.base import StorageError
from app.services.storage.local import open_stored
from app.workers.settings import BrokerSettings

logger = logging.getLogger("patramiq.broker")

_TOKEN = re.compile(rb"[A-Za-z0-9_-]{43,128}")
_SO_PEERCRED = 17  # Linux


def peer_uid(conn: socket.socket) -> int:
    creds = conn.getsockopt(socket.SOL_SOCKET, _SO_PEERCRED, 12)
    return int(struct.unpack("3i", creds)[1])


def _unchanged(fd: int, size: int, sha256: bytes) -> bool:
    if os.fstat(fd).st_size != size:
        return False
    digest, offset = hashlib.sha256(), 0
    while chunk := os.pread(fd, 1 << 20, offset):  # leaves the file offset at 0
        digest.update(chunk)
        offset += len(chunk)
    return digest.digest() == sha256


class Broker:
    def __init__(self, settings: BrokerSettings, engine: AsyncEngine) -> None:
        self._settings = settings
        self._engine = engine
        self._slots = asyncio.Semaphore(settings.broker_concurrency)

    async def resolve(self, token: str) -> tuple[str, int]:
        """(status, descriptor or -1)."""
        async with self._engine.begin() as conn:
            row = (
                await conn.execute(
                    text("SELECT storage_key, size_bytes, sha256 FROM broker_resolve_input(:t)"),
                    {"t": token},
                )
            ).one_or_none()
        if row is None:
            return "no_lease", -1
        try:
            fd = await asyncio.to_thread(
                open_stored, self._settings.storage_local_root, row.storage_key
            )
        except StorageError:
            logger.error("broker_file_missing")
            return "missing", -1
        try:
            if await asyncio.to_thread(_unchanged, fd, row.size_bytes, row.sha256):
                return "ok", fd
        except BaseException:
            os.close(fd)
            raise
        os.close(fd)
        logger.error("broker_file_changed")
        return "changed", -1

    async def _answer(self, conn: socket.socket) -> None:
        loop = asyncio.get_running_loop()
        uid = await asyncio.to_thread(peer_uid, conn)
        if uid not in (self._settings.broker_client_uid, os.getuid()):
            logger.warning("broker_wrong_client")
            return
        message = await asyncio.wait_for(loop.sock_recv(conn, 200), 5)
        fd = -1
        if message == b"H\n":
            status = "healthy"
        elif uid != self._settings.broker_client_uid or not (
            message.endswith(b"\n") and _TOKEN.fullmatch(message[:-1])
        ):
            status = "refused"
        else:
            async with self._slots:
                try:
                    status, fd = await self.resolve(message[:-1].decode())
                except (SQLAlchemyError, OSError):
                    logger.error("broker_error", exc_info=True)
                    status = "error"
        try:
            reply = json.dumps({"status": status}).encode() + b"\n"
            socket.send_fds(conn, [reply], [fd] if fd >= 0 else [])
            logger.info("broker_reply", extra={"status": status})
        finally:
            if fd >= 0:
                os.close(fd)

    async def _handle(self, conn: socket.socket) -> None:
        with conn:
            try:
                await self._answer(conn)
            except (OSError, TimeoutError) as exc:
                logger.warning("broker_connection_error", extra={"reason": type(exc).__name__})

    async def serve(self, stop: asyncio.Event) -> None:
        path = self._settings.broker_socket
        path.unlink(missing_ok=True)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
            server.setblocking(False)
            server.bind(str(path))
            path.chmod(0o660)  # the folder is closed to everyone but the shared group
            server.listen(16)
            logger.info("broker_ready")
            tasks: set[asyncio.Task[None]] = set()
            accept = asyncio.create_task(self._accept(server, tasks))
            await stop.wait()
            accept.cancel()
            await asyncio.gather(accept, *tasks, return_exceptions=True)

    async def _accept(self, server: socket.socket, tasks: set[asyncio.Task[None]]) -> None:
        loop = asyncio.get_running_loop()
        while True:
            conn, _ = await loop.sock_accept(server)
            conn.setblocking(False)
            if len(tasks) >= self._settings.broker_concurrency * 4:
                conn.close()  # the client treats this as unavailable
                continue
            task = asyncio.create_task(self._handle(conn))
            tasks.add(task)
            task.add_done_callback(tasks.discard)


def healthcheck(settings: BrokerSettings) -> int:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(3)
        s.connect(str(settings.broker_socket))
        s.sendall(b"H\n")
        return 0 if s.recv(64) == b'{"status": "healthy"}\n' else 1


async def main() -> None:
    settings = BrokerSettings()
    configure_logging(settings.log_level)
    stop = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        with contextlib.suppress(NotImplementedError):
            asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    engine = create_engine(settings, "patramiq-broker")
    try:
        await Broker(settings, engine).serve(stop)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    if sys.argv[1:] == ["--healthcheck"]:
        raise SystemExit(healthcheck(BrokerSettings()))
    asyncio.run(main())
