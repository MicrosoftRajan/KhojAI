"""API side of the isolated probe: untrusted replies, fail-closed behaviour, BPF layout.
Isolation itself is proven only by tests/sandbox against real containers."""

from __future__ import annotations

import contextlib
import fcntl
import os
import socket
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pypdfium2 as pdfium
import pytest

from app.core.exceptions import AppError
from app.services.documents import pdf_probe
from app.services.documents.validation import probe_pdf_isolated
from tests import pdf_fixtures as fx

Serve = Callable[[bytes | None], Path]


@pytest.fixture
def pdf(tmp_path: Path) -> Path:
    path = tmp_path / "in.pdf"
    path.write_bytes(fx.valid_pdf())
    return path


@pytest.fixture
def serve() -> Iterator[Serve]:
    """One-shot fake service. ``None`` accepts but never answers."""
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
                    message, fds, _, _ = socket.recv_fds(conn, 1, 4)
                    ok = message == b"P" and len(fds) == 1
                    mode = fcntl.fcntl(fds[0], fcntl.F_GETFL) & os.O_ACCMODE if ok else -1
                    for fd in fds:
                        os.close(fd)
                    if reply is None:
                        done.wait(5)
                    elif mode == os.O_RDONLY:
                        with contextlib.suppress(OSError):  # client stops at its cap
                            conn.sendall(reply)

            threads.append(threading.Thread(target=run, daemon=True))
            threads[-1].start()
            return path

        yield _start
        done.set()
        for t in threads:
            t.join(5)


async def _code(pdf: Path, sock: Path, timeout_s: float = 5) -> str | int:
    try:
        result = await probe_pdf_isolated(pdf, socket_path=sock, max_pages=500, timeout_s=timeout_s)
    except AppError as exc:
        return exc.code
    return result.page_count


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        (b'{"status": "ok", "pages": 3}\n', 3),
        (b'{"status": "encrypted"}\n', "pdf_encrypted"),
        (b'{"status": "malformed"}\n', "pdf_malformed"),
        (b'{"status": "failed"}\n', "pdf_rejected"),
        (b'{"status": "timeout"}\n', "pdf_rejected"),
        (b'{"status": "ok", "pages": 501}\n', "pdf_page_limit"),
        (b'{"status": "ok", "pages": true}\n', "pdf_page_limit"),
        (b'{"status": "ok", "pages": "3"}\n', "pdf_page_limit"),
        (b'{"status": ["ok"]}\n', "pdf_rejected"),
        (b"[]\n", "pdf_rejected"),
        (b"\xff\xfe\n", "pdf_rejected"),
        (b"x" * 100_000, "pdf_rejected"),
        (b'{"status": "busy"}\n', "validation_unavailable"),
        (b'{"status": "refused"}\n', "validation_unavailable"),
        (b"", "validation_unavailable"),
    ],
)
async def test_replies(serve: Serve, pdf: Path, reply: bytes, expected: str | int) -> None:
    assert await _code(pdf, serve(reply)) == expected


async def test_missing_service_fails_closed(pdf: Path) -> None:
    assert await _code(pdf, Path("/nonexistent/probe.sock")) == "validation_unavailable"


async def test_silent_service_times_out(serve: Serve, pdf: Path) -> None:
    start = time.monotonic()
    assert await _code(pdf, serve(None), timeout_s=0.3) == "validation_unavailable"
    assert time.monotonic() - start < 3


def test_empty_password_fixture_opens_without_a_password() -> None:
    """Guards the fixture: the probe must reject it by policy, not because it won't open."""
    doc = pdfium.PdfDocument(fx.encrypted_pdf_empty_password())
    assert len(doc) == 1


@pytest.mark.parametrize("machine", ["x86_64", "aarch64"])
def test_seccomp_program(machine: str) -> None:
    """Interprets the BPF for both architectures; CI also runs the native one for real."""
    program = pdf_probe.build_filter(machine)
    arch, allowed, no_exec = pdf_probe._ARCHES[machine]

    def run(nr: int, prot: int = 0, arch_value: int = arch) -> int:
        data = {0: nr, 4: arch_value, 32: prot}
        acc = pc = 0
        while True:
            code, jt, jf, k = program[pc]
            pc += 1
            if code == pdf_probe._LD_W_ABS:
                acc = data[k]
            elif code == pdf_probe._JEQ:
                pc += jt if acc == k else jf
            elif code == pdf_probe._JSET:
                pc += jt if acc & k else jf
            else:
                return k

    allow, kill = pdf_probe._RET_ALLOW, pdf_probe._RET_KILL_PROCESS
    listed = set(allowed.values()) | set(no_exec.values())
    assert {nr for nr in range(600) if run(nr) == allow} == listed
    assert run(allowed["read"], arch_value=arch ^ 1) == kill
    assert run(allowed["read"] | 0x40000000) == kill  # x32 ABI
    for nr in no_exec.values():
        assert run(nr, prot=3) == allow
        assert run(nr, prot=4) == kill


def test_unsupported_architecture_is_refused() -> None:
    with pytest.raises(KeyError):
        pdf_probe.build_filter("riscv64")
