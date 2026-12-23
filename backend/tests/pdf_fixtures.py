"""Generated PDF fixtures (no binaries committed). Byte-exact xref offsets so a strict
parser accepts the valid ones without repair."""

from __future__ import annotations

import hashlib
import os
import struct


def _build(objects: list[bytes], trailer_extra: bytes = b"", version: bytes = b"1.7") -> bytes:
    out = bytearray(b"%PDF-" + version + b"\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for i, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    for off in offsets:
        out += b"%010d 00000 n \n" % off
    out += b"trailer\n<< /Size %d /Root 1 0 R " % (len(objects) + 1) + trailer_extra + b">>\n"
    out += b"startxref\n%d\n%%%%EOF\n" % xref
    return bytes(out)


def valid_pdf(pages: int = 1, salt: bytes | None = None) -> bytes:
    """A real, minimal PDF. ``salt`` makes the bytes (and SHA-256) unique."""
    content = b"BT /F1 12 Tf 72 720 Td (PatramIQ test) Tj ET"
    kids = b" ".join(b"%d 0 R" % (4 + i) for i in range(pages))
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [" + kids + b"] /Count %d >>" % pages,
        b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream",
    ]
    objects += [
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 3 0 R >>"
        for _ in range(pages)
    ]
    info = b""
    if salt is not None:
        objects.append(b"<< /Producer (" + salt.hex().encode() + b") >>")
        info = b"/Info %d 0 R " % len(objects)
    return _build(objects, trailer_extra=info)


def unique_pdf(pages: int = 1) -> bytes:
    return valid_pdf(pages, salt=os.urandom(8))


def encrypted_pdf() -> bytes:
    """Standard security handler (RC4) with a non-empty user password."""
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] >>",
        b"<< /Filter /Standard /V 1 /R 2 /O <"
        + b"a1" * 32
        + b"> /U <"
        + b"b2" * 32
        + b"> /P -4 >>",
    ]
    ident = b"<" + b"c3" * 16 + b">"
    return _build(objects, trailer_extra=b"/Encrypt 4 0 R /ID [" + ident + b" " + ident + b"] ")


def _rc4(key: bytes, data: bytes) -> bytes:
    s, j, out = list(range(256)), 0, bytearray()
    for i in range(256):
        j = (j + s[i] + key[i % len(key)]) % 256
        s[i], s[j] = s[j], s[i]
    i = j = 0
    for byte in data:
        i = (i + 1) % 256
        j = (j + s[i]) % 256
        s[i], s[j] = s[j], s[i]
        out.append(byte ^ s[(s[i] + s[j]) % 256])
    return bytes(out)


def encrypted_pdf_empty_password() -> bytes:
    """Really encrypted (standard handler, revision 2) but opens without a password, like
    "restricted" PDFs that only set owner permissions."""
    pad = bytes.fromhex("28BF4E5E4E758A4164004E56FFFA01082E2E00B6D0683E802F0CA9FE6453697A")
    ident, permissions = b"\xc3" * 16, -4

    def md5(data: bytes) -> bytes:
        return hashlib.md5(data, usedforsecurity=False).digest()

    owner = _rc4(md5(pad)[:5], pad)
    key = md5(pad + owner + struct.pack("<i", permissions) + ident)[:5]
    user = _rc4(key, pad)
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] >>",
        b"<< /Filter /Standard /V 1 /R 2 /O <%s> /U <%s> /P %d >>"
        % (owner.hex().encode(), user.hex().encode(), permissions),
    ]
    hex_id = b"<" + ident.hex().encode() + b">"
    return _build(objects, trailer_extra=b"/Encrypt 4 0 R /ID [" + hex_id + hex_id + b"] ")


def truncated_pdf() -> bytes:
    data = valid_pdf(3)
    return data[: len(data) // 3]


def garbage_after_header() -> bytes:
    return b"%PDF-1.7\n" + os.urandom(4096)


# ---- files that are not PDFs at all --------------------------------------------------
EXE = b"MZ\x90\x00\x03\x00\x00\x00\x04\x00\x00\x00\xff\xff\x00\x00" + b"\x00" * 200
PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + b"\x00" * 200
HTML = b"<html><script>alert(1)</script></html>"
ZIP = b"PK\x03\x04" + b"\x00" * 200


def polyglot_leading_garbage() -> bytes:
    """PDF header not at offset 0 (readers that scan for it would accept this)."""
    return b"GIF89a/*" + b"\x00" * 16 + valid_pdf()
