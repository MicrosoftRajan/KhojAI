"""Upload validation: filename normalisation, signature check, sandboxed PDF probe."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import socket
import sys
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote

from anyio import to_thread

from app.core.exceptions import AppError, ServiceUnavailableError

logger = logging.getLogger(__name__)

PROBE_SCRIPT = Path(__file__).with_name("pdf_probe.py")
MAX_FILENAME_BYTES = 255
_MAX_REPLY = 4096
DEFAULT_FILENAME = "document.pdf"
# Strict: the header must be at offset 0 (no leading bytes: polyglot defence).
_SIGNATURE_RE = re.compile(rb"^%PDF-[12]\.[0-9]")
SIGNATURE_PREFIX_LEN = 8
_BIDI_AND_INVISIBLE = {
    *range(0x202A, 0x202F),  # LRE..RLO (incl. RIGHT-TO-LEFT OVERRIDE)
    *range(0x2066, 0x206A),  # LRI..PDI
    0x200E,
    0x200F,
    0x061C,
    0xFEFF,
    0x200B,
    0x200C,
    0x200D,
}


class InvalidDocumentError(AppError):
    status_code = 422
    code = "invalid_document"
    message = "The file is not an acceptable PDF document."

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def invalid_signature() -> InvalidDocumentError:
    return InvalidDocumentError("invalid_file_signature", "The file is not a PDF document.")


def normalize_filename(raw: str | None) -> str:
    """Display-only name. Never used for any filesystem operation."""
    if not raw:
        return DEFAULT_FILENAME
    try:
        decoded = unquote(raw, encoding="utf-8", errors="strict")
    except UnicodeDecodeError:
        return DEFAULT_FILENAME
    name = unicodedata.normalize("NFKC", decoded)
    name = re.split(r"[/\\]", name)[-1]  # last path component only
    name = "".join(
        ch
        for ch in name
        if ord(ch) not in _BIDI_AND_INVISIBLE and unicodedata.category(ch) not in ("Cc", "Cf")
    )
    name = re.sub(r"\s+", " ", name).strip().lstrip(".").strip()
    encoded = name.encode("utf-8")
    if len(encoded) > MAX_FILENAME_BYTES:
        name = encoded[:MAX_FILENAME_BYTES].decode("utf-8", errors="ignore").rstrip()
    return name or DEFAULT_FILENAME


def check_signature(head: bytes) -> None:
    if not _SIGNATURE_RE.match(head[:SIGNATURE_PREFIX_LEN]):
        raise invalid_signature()


@dataclass(frozen=True)
class ProbeResult:
    page_count: int


class ValidationUnavailableError(ServiceUnavailableError):
    code = "validation_unavailable"
    message = "Document validation is temporarily unavailable."


def _open_input(path: Path) -> int:
    return os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)


def _interpret(result: object, max_pages: int) -> ProbeResult:
    """The probe handled hostile input, so its answer is untrusted too."""
    status = result.get("status") if isinstance(result, dict) else None
    if status == "encrypted":
        raise InvalidDocumentError(
            "pdf_encrypted", "Encrypted or password-protected PDFs are not supported."
        )
    if status == "malformed":
        raise InvalidDocumentError("pdf_malformed", "The PDF is malformed or corrupted.")
    if status != "ok" or not isinstance(result, dict):
        # Crash, timeout, resource-limit or seccomp kill, or unexpected output.
        logger.warning("pdf_probe_failed")
        raise InvalidDocumentError("pdf_rejected", "The PDF could not be validated.")
    pages = result.get("pages")
    if type(pages) is not int or pages < 1 or pages > max_pages:
        raise InvalidDocumentError(
            "pdf_page_limit", f"The PDF must have between 1 and {max_pages} pages."
        )
    return ProbeResult(page_count=pages)


def _parse_line(raw: bytes) -> object:
    try:
        return json.loads(raw)
    except ValueError:
        return None


def _exchange(path: Path, socket_path: Path, timeout_s: float) -> bytes:
    """Blocking: hand one read-only descriptor to the probe service, read one line back."""
    deadline = time.monotonic() + timeout_s
    fd = _open_input(path)
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(timeout_s)
            conn.connect(str(socket_path))
            socket.send_fds(conn, [b"P"], [fd])
            out = b""
            while not out.endswith(b"\n") and len(out) <= _MAX_REPLY:
                conn.settimeout(max(0.001, deadline - time.monotonic()))
                chunk = conn.recv(_MAX_REPLY)
                if not chunk:
                    break
                out += chunk
            return out
    finally:
        os.close(fd)


async def probe_pdf_isolated(
    path: Path, *, socket_path: Path, max_pages: int, timeout_s: float
) -> ProbeResult:
    """Validate in the separate, network-less probe container. Fails closed: when the
    service cannot answer, the upload is refused and nothing is parsed locally."""
    try:
        raw = await to_thread.run_sync(_exchange, path, socket_path, timeout_s)
    except OSError as exc:  # includes TimeoutError, missing socket, refused connection
        logger.error("pdf_probe_unavailable", extra={"reason": type(exc).__name__})
        raise ValidationUnavailableError from None
    result = _parse_line(raw)
    status = result.get("status") if isinstance(result, dict) else None
    if not raw or status in ("busy", "refused"):
        reason = status if isinstance(status, str) else "closed"
        logger.error("pdf_probe_unavailable", extra={"reason": reason})
        raise ValidationUnavailableError
    return _interpret(result, max_pages)


async def probe_pdf(
    path: Path, *, max_pages: int, timeout_s: float, memory_mb: int, cpu_s: int
) -> ProbeResult:
    """DEV/TEST ONLY: probe in a child of this process. Not an isolation boundary (it
    shares this process's user, mounts and network); refused in staging and production."""
    fd = _open_input(path)
    try:
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-I",
            str(PROBE_SCRIPT),
            str(memory_mb),
            str(cpu_s),
            "dev",
            stdin=fd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env={},
            start_new_session=True,
            close_fds=True,
        )
    finally:
        os.close(fd)
    try:
        if proc.stdout is None:  # PIPE was requested; defensive
            raise InvalidDocumentError("pdf_rejected", "The PDF could not be validated.")
        out = await asyncio.wait_for(proc.stdout.read(_MAX_REPLY), timeout=timeout_s)
        returncode = await asyncio.wait_for(proc.wait(), timeout=timeout_s)
    except TimeoutError:
        logger.warning("pdf_probe_timeout")
        raise InvalidDocumentError("pdf_rejected", "The PDF could not be validated.") from None
    finally:
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            with contextlib.suppress(Exception):
                await proc.wait()
    return _interpret(_parse_line(out) if returncode == 0 else None, max_pages)
