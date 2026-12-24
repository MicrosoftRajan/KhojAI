"""Page renderer without its container: sizes, hostile child output, untrusted replies.
Isolation, fonts and real rendering are proven only by tests/sandbox."""

from __future__ import annotations

import contextlib
import ctypes
import json
import os
import random
import socket
import struct
import tempfile
import threading
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from app.services.documents import pdf_render, rendering
from app.services.documents.pdf_render_server import RenderSupervisor, encode_png
from tests import pdf_fixtures as fx
from tests.render_fixtures import decode_png

HEADER = pdf_render.HEADER
LIMITS = {"dpi": 200, "max_pixels": 6_000_000, "max_side": 2500}


# ---------------------------------------------------------------- page size ----------


@pytest.mark.parametrize(
    ("page", "pixels"),
    [
        ((612, 792), (1700, 2200)),  # US Letter at 200 DPI
        ((595.28, 841.89), (1653, 2338)),  # A4
        ((842, 1191), (1767, 2500)),  # A3: longest side
        ((14_400, 14_400), (2449, 2449)),  # largest PDF page: pixel count
        ((14_400, 1), (2500, 1)),
        ((0.001, 0.001), (1, 1)),
        ((1e-30, 1e30), (1, 2500)),
    ],
)
def test_page_size_in_pixels(page: tuple[float, float], pixels: tuple[int, int]) -> None:
    assert pdf_render.target_size(*page, **LIMITS) == pixels


@pytest.mark.parametrize("bad", [0.0, -5.0, float("nan"), float("inf"), float("-inf")])
def test_unusable_page_boxes(bad: float) -> None:
    assert pdf_render.target_size(bad, 100, **LIMITS) is None
    assert pdf_render.target_size(100, bad, **LIMITS) is None


def test_no_page_size_exceeds_the_limits() -> None:
    rng = random.Random(42)  # noqa: S311
    for _ in range(20_000):
        page = [10 ** rng.uniform(-38, 38) for _ in range(2)]
        size = pdf_render.target_size(*page, **LIMITS)
        assert size is not None
        assert min(size) >= 1 and max(size) <= 2500 and size[0] * size[1] <= 6_000_000


# ---------------------------------------------------------------- fonts --------------


def test_fallback_font_replaces_only_non_standard_fonts() -> None:
    table = b"glyf-data"
    font = struct.pack(">IHHHH", 0x10000, 1, 0, 0, 0)
    font += b"glyf" + struct.pack(">III", 0, 28, len(table)) + table
    fonts = pdf_render.FallbackFonts(font)

    def ask(name: bytes) -> int | None:
        return fonts._map(None, 400, 0, 0, 0, ctypes.create_string_buffer(name), None)

    assert [ask(n) for n in (b"Helvetica", b"Times-Roman", b"CourierNew,Bold")] == [None] * 3
    assert fonts.substituted == set()
    assert ask(b"Mangal") == ask(b"Mangal") == ask(b"Calibri") == 1
    assert fonts.substituted == {b"Mangal", b"Calibri"}

    out = ctypes.create_string_buffer(64)
    glyf = int.from_bytes(b"glyf", "big")
    assert fonts._data(None, 1, 0, None, 0) == len(font)
    assert fonts._data(None, 1, glyf, None, 0) == len(table)
    assert fonts._data(None, 1, glyf, out, len(table) - 1) == len(table)
    assert out.raw == bytes(64)  # too small a buffer is never written
    assert fonts._data(None, 1, glyf, out, 64) == len(table)
    assert out.raw[: len(table) + 1] == table + b"\0"
    assert fonts._data(None, 1, int.from_bytes(b"ttcf", "big"), out, 64) == 0


# ---------------------------------------------------------------- supervisor ---------


def test_png_round_trip() -> None:
    pixels = os.urandom(7 * 5 * 3)
    png = encode_png(7, 5, memoryview(pixels))
    assert decode_png(png) == (7, 5, pixels)
    assert png == encode_png(7, 5, memoryview(pixels))


def test_supervisor_builds_the_image_itself() -> None:
    reply, png = RenderSupervisor().build_reply(HEADER.pack(0, 2, 1, 4, 9) + b"\1\2\3\4\5\6")
    assert reply == {
        "status": "ok",
        "width": 2,
        "height": 1,
        "substituted_fonts": 4,
        "unreadable_images": 9,
        "bytes": len(png),
    }
    assert decode_png(png) == (2, 1, b"\1\2\3\4\5\6")


@pytest.mark.parametrize(
    ("status", "name"), [(1, "encrypted"), (2, "malformed"), (3, "no_page"), (4, "failed")]
)
def test_supervisor_failure_statuses(status: int, name: str) -> None:
    assert RenderSupervisor().build_reply(HEADER.pack(status, 0, 0, 0, 0)) == (
        {"status": name},
        b"",
    )


@pytest.mark.parametrize(
    "out",
    [
        b"",
        HEADER.pack(0, 1, 1, 0, 0)[:-1],
        HEADER.pack(0, 0, 0, 0, 0),
        HEADER.pack(0, 0, 5, 0, 0),
        HEADER.pack(0, 2, 1, 0, 0) + b"x" * 5,
        HEADER.pack(0, 2, 1, 0, 0) + b"x" * 7,
        HEADER.pack(0, 2501, 1, 0, 0) + b"x" * 7503,
        HEADER.pack(0, 1, 2501, 0, 0) + b"x" * 7503,
        HEADER.pack(0, 2500, 2401, 0, 0) + bytes(2500 * 2401 * 3),
        HEADER.pack(0, 2**32 - 1, 2**32 - 1, 0, 0),
        HEADER.pack(2, 0, 0, 0, 0) + b"extra",
    ],
)
def test_supervisor_rejects_inconsistent_output(out: bytes) -> None:
    assert RenderSupervisor().build_reply(out) == ({"status": "failed"}, b"")


# ---------------------------------------------------------------- client -------------

Serve = Callable[[bytes | None], Path]


@pytest.fixture
def pdf(tmp_path: Path) -> Iterator[int]:
    path = tmp_path / "in.pdf"
    path.write_bytes(fx.valid_pdf())
    fd = os.open(path, os.O_RDONLY)
    yield fd
    os.close(fd)  # fails the test if the client closed it


@pytest.fixture
def serve() -> Iterator[Serve]:
    """One-shot fake service that checks the request. ``None`` never answers."""
    done = threading.Event()
    threads: list[threading.Thread] = []
    with tempfile.TemporaryDirectory(dir="/tmp") as folder:

        def _start(reply: bytes | None) -> Path:
            path = Path(folder) / "s"
            server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            server.bind(str(path))
            server.listen(1)

            def run() -> None:
                conn, _ = server.accept()
                with server, conn:
                    message, fds, _, _ = socket.recv_fds(conn, 16, 4)
                    for fd in fds:
                        os.close(fd)
                    if reply is None:
                        done.wait(5)
                    elif message == b"R\0\0\0\7" and len(fds) == 1:
                        with contextlib.suppress(OSError):  # client stops at its cap
                            conn.sendall(reply)

            threads.append(threading.Thread(target=run, daemon=True))
            threads[-1].start()
            return path

        yield _start
        done.set()
        for t in threads:
            t.join(5)


async def _render(fd: int, sock: Path, page: int = 7, timeout_s: float = 5) -> object:
    try:
        return await rendering.render_page(fd, page, socket_path=sock, timeout_s=timeout_s)
    except rendering.PageRenderError as exc:
        return exc.code, exc.retryable


PNG = encode_png(2, 1, memoryview(b"\1\2\3\4\5\6"))
GOOD = {
    "status": "ok",
    "width": 2,
    "height": 1,
    "substituted_fonts": 3,
    "unreadable_images": 5,
    "bytes": len(PNG),
}
FAILED = ("render_failed", False)
UNAVAILABLE = ("renderer_unavailable", True)


def _reply(image: bytes = PNG, **changes: object) -> bytes:
    return json.dumps({**GOOD, **changes}).encode() + b"\n" + image


async def test_client_returns_the_page(serve: Serve, pdf: int) -> None:
    assert await _render(pdf, serve(_reply())) == rendering.RenderedPage(PNG, 2, 1, 3, 5)


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("encrypted", ("pdf_encrypted", False)),
        ("malformed", ("pdf_malformed", False)),
        ("no_page", ("page_missing", False)),
        ("failed", FAILED),
        ("timeout", ("render_timeout", False)),
        ("busy", UNAVAILABLE),
        ("refused", UNAVAILABLE),
        ("/run/secrets", FAILED),
        (["ok"], FAILED),
        (None, FAILED),
    ],
)
async def test_client_failure_codes(
    serve: Serve, pdf: int, status: object, expected: tuple[str, bool]
) -> None:
    reply = json.dumps({"status": status}).encode() + b"\n"
    assert await _render(pdf, serve(reply)) == expected


@pytest.mark.parametrize(
    "reply",
    [
        b"[]\n",
        b"\xff\xfe\n",
        b"no newline",
        b"x" * 100_000,
        _reply(width=True),
        _reply(width="2"),
        _reply(width=0),
        _reply(width=3),  # not what the image says
        _reply(width=2501),
        _reply(height=-1),
        _reply(width=2500, height=2401),
        _reply(substituted_fonts=None),
        _reply(unreadable_images=None),
        _reply(bytes=0),
        _reply(bytes=len(PNG) + 1),
        _reply(bytes=len(PNG) - 1),
        _reply(bytes=10**9),
        _reply(image=b""),
        _reply(image=PNG + b"x"),
        _reply(image=b"GIF89a" + PNG[6:]),
        _reply(image=PNG[:24] + b"\x10" + PNG[25:]),  # 16 bits per channel
    ],
)
async def test_client_rejects_a_dishonest_service(serve: Serve, pdf: int, reply: bytes) -> None:
    assert await _render(pdf, serve(reply)) == FAILED


async def test_client_enforces_its_own_pixel_limit(serve: Serve, pdf: int) -> None:
    """A consistent image that only a misconfigured or compromised service would send."""
    png = encode_png(2500, 2401, memoryview(bytes(2500 * 2401 * 3)))
    reply = _reply(image=png, width=2500, height=2401, bytes=len(png))
    assert await _render(pdf, serve(reply)) == FAILED


async def test_client_fails_closed_without_a_service(serve: Serve, pdf: int) -> None:
    assert await _render(pdf, Path("/nonexistent/render.sock")) == UNAVAILABLE
    assert await _render(pdf, serve(b"")) == UNAVAILABLE


async def test_client_times_out(serve: Serve, pdf: int) -> None:
    assert await _render(pdf, serve(None), timeout_s=0.3) == UNAVAILABLE


@pytest.mark.parametrize("page", [0, -1, 2**32])
async def test_client_rejects_impossible_pages(pdf: int, page: int) -> None:
    assert await _render(pdf, Path("/nonexistent"), page=page) == ("page_missing", False)
