"""Filename normalisation, signature check and the real sandboxed PDF probe."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.services.documents.validation import (
    DEFAULT_FILENAME,
    InvalidDocumentError,
    check_signature,
    normalize_filename,
    probe_pdf,
)
from tests import pdf_fixtures as fx

# ---------------------------------------------------------------- filenames ----------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("report.pdf", "report.pdf"),
        ("../../etc/passwd", "passwd"),
        ("..%2F..%2Fetc%2Fpasswd.pdf", "passwd.pdf"),
        ("C:\\Windows\\System32\\evil.pdf", "evil.pdf"),
        ("%E0%A4%B9%E0%A4%BF%E0%A4%82%E0%A4%A6%E0%A5%80.pdf", "हिंदी.pdf"),
        ("invoice\u202egpj.pdf", "invoicegpj.pdf"),  # right-to-left override stripped
        ("a\x00b\x1fc.pdf", "abc.pdf"),
        ("  many   spaces .pdf ", "many spaces .pdf"),
        ("...hidden.pdf", "hidden.pdf"),
        ("..", DEFAULT_FILENAME),
        ("", DEFAULT_FILENAME),
        (None, DEFAULT_FILENAME),
        ("%FF%FE", DEFAULT_FILENAME),  # invalid UTF-8
        ("\uff52\uff45\uff50.pdf", "rep.pdf"),  # fullwidth -> NFKC
    ],
)
def test_normalize_filename(raw: str | None, expected: str) -> None:
    assert normalize_filename(raw) == expected


def test_normalize_filename_caps_bytes_without_splitting_characters() -> None:
    name = normalize_filename("ह" * 200)
    assert len(name.encode()) <= 255
    name.encode().decode("utf-8")  # still valid UTF-8


# ---------------------------------------------------------------- signature ----------


@pytest.mark.parametrize("head", [b"%PDF-1.7\n", b"%PDF-2.0\r\n", b"%PDF-1.4 rest"])
def test_signature_accepts_pdf_header(head: bytes) -> None:
    check_signature(head)


@pytest.mark.parametrize(
    "head",
    [
        fx.EXE,
        fx.PNG,
        fx.HTML,
        fx.ZIP,
        b"",
        b"%PDF",
        b"%PDF-3.0",
        b" %PDF-1.7",
        b"\xef\xbb\xbf%PDF-1.7",
        fx.polyglot_leading_garbage()[:16],
    ],
)
def test_signature_rejects_non_pdf(head: bytes) -> None:
    with pytest.raises(InvalidDocumentError) as err:
        check_signature(head)
    assert err.value.code == "invalid_file_signature"


# ---------------------------------------------------------------- sandboxed probe ----


async def _probe(tmp_path: Path, data: bytes, max_pages: int = 500) -> int:
    path = tmp_path / "in.pdf"
    path.write_bytes(data)
    result = await probe_pdf(path, max_pages=max_pages, timeout_s=20, memory_mb=1024, cpu_s=10)
    return result.page_count


async def test_probe_accepts_valid_pdf(tmp_path: Path) -> None:
    assert await _probe(tmp_path, fx.valid_pdf(3)) == 3


@pytest.mark.parametrize(
    ("data", "code"),
    [
        (fx.encrypted_pdf(), "pdf_encrypted"),
        (fx.encrypted_pdf_empty_password(), "pdf_encrypted"),
        (fx.truncated_pdf(), "pdf_malformed"),
        (fx.garbage_after_header(), "pdf_malformed"),
    ],
)
async def test_probe_rejects_bad_pdfs(tmp_path: Path, data: bytes, code: str) -> None:
    with pytest.raises(InvalidDocumentError) as err:
        await _probe(tmp_path, data)
    assert err.value.code == code


async def test_probe_enforces_page_limit(tmp_path: Path) -> None:
    with pytest.raises(InvalidDocumentError) as err:
        await _probe(tmp_path, fx.valid_pdf(501))
    assert err.value.code == "pdf_page_limit"


async def test_probe_timeout_kills_and_rejects(tmp_path: Path) -> None:
    path = tmp_path / "in.pdf"
    path.write_bytes(fx.valid_pdf())
    with pytest.raises(InvalidDocumentError) as err:
        await probe_pdf(path, max_pages=500, timeout_s=0.001, memory_mb=1024, cpu_s=10)
    assert err.value.code == "pdf_rejected"


async def test_probe_memory_limit_failure_is_rejected_not_accepted(tmp_path: Path) -> None:
    """With a starvation memory limit the probe dies before reporting; that must fail
    closed (Linux enforces RLIMIT_AS; on macOS the limit is advisory)."""
    import sys

    path = tmp_path / "in.pdf"
    path.write_bytes(fx.valid_pdf())
    if sys.platform != "linux":
        pytest.skip("RLIMIT_AS is not enforced on this platform")
    with pytest.raises(InvalidDocumentError) as err:
        # Far below what any Python needs. At 32 MB the result depended on the Python build.
        await probe_pdf(path, max_pages=500, timeout_s=20, memory_mb=8, cpu_s=10)
    assert err.value.code == "pdf_rejected"
