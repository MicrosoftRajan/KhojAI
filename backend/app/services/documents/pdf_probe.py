"""Sandboxed PDF structure probe. Runs ONLY as a separate, single-use process:

    python -I pdf_probe.py <memory_mb> <cpu_s> <strict|dev>     (PDF on stdin, read-only)

Self-contained by design (stdlib + pypdfium2 only): ``-I`` isolated mode puts neither the
script directory nor the working directory on sys.path and ignores PYTHON* variables, so
nothing from the application or the environment is importable or influential.

Order matters: resource limits -> load PDFium -> map the input -> close every other
descriptor -> seccomp allowlist -> only then parse. From that point the process can use
memory, read or write descriptors it already holds, and exit. Any other system call (open,
socket, fork, execve, ptrace, kill, ...) kills it. It reports only structure (load success,
encryption, page count) as one JSON line; it never renders, extracts text or runs JavaScript.

``strict`` (the isolated service) refuses to parse without the seccomp filter. ``dev``
additionally tolerates non-Linux hosts, where no filter exists: that is NOT isolation.
"""

from __future__ import annotations

import contextlib
import ctypes
import json
import mmap
import os
import platform
import resource
import sys

_PR_SET_SECCOMP = 22
_PR_SET_NO_NEW_PRIVS = 38
_SECCOMP_MODE_FILTER = 2
_RET_KILL_PROCESS = 0x80000000
_RET_ALLOW = 0x7FFF0000
_LD_W_ABS, _JEQ, _JSET, _RET = 0x20, 0x15, 0x45, 0x06
_OFF_NR, _OFF_ARCH, _OFF_ARG2_LOW = 0, 4, 32  # struct seccomp_data, little endian
_PROT_EXEC = 4

# machine -> (AUDIT_ARCH, plain allowlist, calls allowed only without PROT_EXEC in arg 2)
_ARCHES: dict[str, tuple[int, dict[str, int], dict[str, int]]] = {
    "x86_64": (
        0xC000003E,
        {
            "read": 0,
            "write": 1,
            "close": 3,
            "lseek": 8,
            "munmap": 11,
            "brk": 12,
            "rt_sigaction": 13,
            "rt_sigprocmask": 14,
            "rt_sigreturn": 15,
            "mremap": 25,
            "madvise": 28,
            "exit": 60,
            "futex": 202,
            "clock_gettime": 228,
            "exit_group": 231,
            "getrandom": 318,
        },
        {"mmap": 9, "mprotect": 10},
    ),
    "aarch64": (
        0xC00000B7,
        {
            "read": 63,
            "write": 64,
            "close": 57,
            "lseek": 62,
            "munmap": 215,
            "brk": 214,
            "rt_sigaction": 134,
            "rt_sigprocmask": 135,
            "rt_sigreturn": 139,
            "mremap": 216,
            "madvise": 233,
            "exit": 93,
            "futex": 98,
            "clock_gettime": 113,
            "exit_group": 94,
            "getrandom": 278,
        },
        {"mmap": 222, "mprotect": 226},
    ),
}


class _SockFilter(ctypes.Structure):
    _fields_ = [
        ("code", ctypes.c_uint16),
        ("jt", ctypes.c_uint8),
        ("jf", ctypes.c_uint8),
        ("k", ctypes.c_uint32),
    ]


class _SockFprog(ctypes.Structure):
    _fields_ = [("len", ctypes.c_uint16), ("filter", ctypes.POINTER(_SockFilter))]


def build_filter(machine: str) -> list[tuple[int, int, int, int]]:
    """Classic BPF: wrong architecture or anything not listed -> kill the process."""
    arch, allowed, no_exec = _ARCHES[machine]  # KeyError on unsupported machines: refuse
    prog = [
        (_LD_W_ABS, 0, 0, _OFF_ARCH),
        (_JEQ, 1, 0, arch),
        (_RET, 0, 0, _RET_KILL_PROCESS),
        (_LD_W_ABS, 0, 0, _OFF_NR),
    ]
    for nr in allowed.values():
        prog += [(_JEQ, 0, 1, nr), (_RET, 0, 0, _RET_ALLOW)]
    for nr in no_exec.values():
        prog += [
            (_JEQ, 0, 4, nr),
            (_LD_W_ABS, 0, 0, _OFF_ARG2_LOW),
            (_JSET, 0, 1, _PROT_EXEC),
            (_RET, 0, 0, _RET_KILL_PROCESS),
            (_RET, 0, 0, _RET_ALLOW),
        ]
    prog.append((_RET, 0, 0, _RET_KILL_PROCESS))
    return prog


def install_seccomp() -> None:
    """Irreversibly restrict this process. Raises if the kernel does not accept it."""
    program = build_filter(platform.machine())
    array = (_SockFilter * len(program))(*(_SockFilter(*ins) for ins in program))
    fprog = _SockFprog(len(program), array)
    libc = ctypes.CDLL(None, use_errno=True)
    zero = ctypes.c_ulong(0)
    if libc.prctl(_PR_SET_NO_NEW_PRIVS, ctypes.c_ulong(1), zero, zero, zero) != 0:
        raise OSError(ctypes.get_errno(), "no_new_privs refused")
    if (
        libc.prctl(
            _PR_SET_SECCOMP, ctypes.c_ulong(_SECCOMP_MODE_FILTER), ctypes.byref(fprog), zero, zero
        )
        != 0
    ):
        raise OSError(ctypes.get_errno(), "seccomp filter refused")


def _limit(kind: int, value: int, *, strict: bool) -> None:
    # macOS does not enforce RLIMIT_AS; tolerated only in dev mode.
    with contextlib.nullcontext() if strict else contextlib.suppress(ValueError, OSError):
        resource.setrlimit(kind, (value, value))


def apply_limits(memory_bytes: int, cpu_s: int, *, strict: bool) -> None:
    _limit(resource.RLIMIT_AS, memory_bytes, strict=strict)
    _limit(resource.RLIMIT_CPU, cpu_s, strict=strict)
    _limit(resource.RLIMIT_FSIZE, 0, strict=strict)
    _limit(resource.RLIMIT_CORE, 0, strict=strict)
    _limit(resource.RLIMIT_NOFILE, 32, strict=strict)


def lock_down(*, strict: bool) -> None:
    """Close everything except stdin/stdout/stderr, then install the filter."""
    os.closerange(3, 1024)
    if sys.platform == "linux":
        install_seccomp()
    elif strict:
        raise OSError("seccomp is unavailable on this platform")


def _emit(result: dict[str, object]) -> None:
    os.write(1, (json.dumps(result) + "\n").encode())


def main() -> int:
    if len(sys.argv) != 4 or sys.argv[3] not in ("strict", "dev"):
        return 2
    memory_mb, cpu_s, strict = int(sys.argv[1]), int(sys.argv[2]), sys.argv[3] == "strict"
    size = os.fstat(0).st_size
    # The input is a file-backed mapping; it does not count against the parser's budget.
    apply_limits(memory_mb * 1024 * 1024 + size, cpu_s, strict=strict)

    import pypdfium2 as pdfium
    import pypdfium2.raw as pdfium_c

    # Copy-on-write view: PDFium gets a stable pointer and the file is never written.
    view = mmap.mmap(0, size, access=mmap.ACCESS_COPY)
    data = (ctypes.c_ubyte * size).from_buffer(view)

    lock_down(strict=strict)
    # ---- untrusted bytes are parsed only below this line ----
    try:
        pdf = pdfium.PdfDocument(data)
    except pdfium.PdfiumError as exc:
        code = getattr(exc, "err_code", None)
        if code == pdfium_c.FPDF_ERR_PASSWORD or code == pdfium_c.FPDF_ERR_SECURITY:
            _emit({"status": "encrypted"})
        else:
            _emit({"status": "malformed"})
        return 0
    # Any security handler means encrypted, even when it opens with an empty user
    # password (owner-password restrictions): rejected by policy.
    if pdfium_c.FPDF_GetSecurityHandlerRevision(pdf.raw) != -1:
        _emit({"status": "encrypted"})
        return 0
    _emit({"status": "ok", "pages": len(pdf)})
    return 0


if __name__ == "__main__":
    # os._exit: no interpreter teardown (and no PDFium destructors) after parsing.
    code = 1
    try:
        code = main()
    finally:
        os._exit(code)
