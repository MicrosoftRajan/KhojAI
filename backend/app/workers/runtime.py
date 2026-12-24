"""What every worker process shares: the claim loop, stopping, and the health file."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal
import time
from collections.abc import Awaitable, Callable
from pathlib import Path

logger = logging.getLogger("patramiq.worker")

_ALIVE = Path("/tmp/patramiq-worker-alive")  # noqa: S108  # nosec B108 - private tmpfs
_ALIVE_EVERY_S = 10
ERROR_PAUSE_S = 10

RunOnce = Callable[[asyncio.Event], Awaitable[bool]]


async def sleep(stop: asyncio.Event, seconds: float) -> None:
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(stop.wait(), seconds)


async def _report_alive() -> None:
    while True:
        await asyncio.to_thread(_ALIVE.touch)
        await asyncio.sleep(_ALIVE_EVERY_S)


async def work(run_once: RunOnce, stop: asyncio.Event, poll_s: float) -> None:
    while not stop.is_set():
        try:
            busy = await run_once(stop)
        except Exception:
            # Usually the database. The lease of a job in progress runs out by itself.
            logger.error("worker_error", exc_info=True)
            await sleep(stop, ERROR_PAUSE_S)
            continue
        if not busy:
            await sleep(stop, poll_s)


def stop_on_signals() -> asyncio.Event:
    stop = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    return stop


async def serve(run_once: RunOnce, stop: asyncio.Event, poll_s: float) -> None:
    alive = asyncio.create_task(_report_alive())
    logger.info("worker_ready")
    try:
        await work(run_once, stop, poll_s)
    finally:
        alive.cancel()
        logger.info("worker_stopped")


def healthcheck() -> int:
    try:
        return 0 if time.time() - _ALIVE.stat().st_mtime < _ALIVE_EVERY_S * 3 else 1
    except FileNotFoundError:
        return 1
