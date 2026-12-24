"""Sandboxed PDF page renderer. Runs ONLY as a separate, single-use process:

    python -I pdf_render.py <page> <memory_mb> <cpu_s> <max_pixels> <max_side> <dpi>
                                                                (PDF on stdin, read-only)

Same order and same seccomp allowlist as ``pdf_probe.py``: resource limits -> load PDFium and
the fallback font -> map the input -> close other descriptors -> seccomp -> only then parse.

Output: ``HEADER`` and, for status OK, exactly ``width * height * 3`` bytes of RGB. Raw pixels
on purpose: whatever a hostile PDF does to this process, its output can only ever be an
image of the checked size, never a crafted PNG for a later decoder.

Fonts: PDFium's own font lookup opens system files, which the sandbox kills, even for a plain
Helvetica that is not embedded. It is replaced by ``FallbackFonts``, which answers from
memory only.
"""

from __future__ import annotations

import ctypes
import math
import mmap
import os
import struct
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING or __package__:
    from app.services.documents import pdf_probe
else:  # run as a script with -I: the script's own (root-owned, read-only) folder only
    sys.path.insert(0, str(Path(__file__).parent))
    import pdf_probe

# status, width, height, substituted fonts, unreadable images
HEADER = struct.Struct(">BIIHH")
OK, ENCRYPTED, MALFORMED, NO_PAGE = range(4)
FONT_FILE = Path(__file__).with_name("fallback.ttf")
_POINTS_PER_INCH = 72
# PDFium carries its own versions of these and maps common names (Arial, ...) to them.
_STANDARD = (b"helvetica", b"times", b"courier", b"symbol", b"zapfdingbats")


def target_size(
    width_pt: float, height_pt: float, *, dpi: int, max_pixels: int, max_side: int
) -> tuple[int, int] | None:
    """Pixel size of a page: ``dpi``, reduced to fit both limits. None: unusable page box."""
    if not all(math.isfinite(v) and v > 0 for v in (width_pt, height_pt)):
        return None
    scale = min(
        dpi / _POINTS_PER_INCH,
        max_side / max(width_pt, height_pt),
        math.sqrt(max_pixels / width_pt / height_pt),
    )
    width, height = (max(1, min(max_side, int(v * scale))) for v in (width_pt, height_pt))
    return (width, height) if width * height <= max_pixels else None


def is_standard(face: bytes) -> bool:
    return face.lower().startswith(_STANDARD)


class FallbackFonts:
    """FPDF_SYSFONTINFO backed by one Latin + Devanagari font in memory, used for every font
    that is neither embedded nor standard. PDFium's own substitutes have no Devanagari: that
    text would vanish without a trace. Keep a reference to this object while PDFium runs."""

    def __init__(self, font: bytes) -> None:
        self._font = ctypes.create_string_buffer(font, len(font))
        self._tables = {
            font[r : r + 4]: struct.unpack_from(">II", font, r + 8)
            for r in range(12, 12 + 16 * struct.unpack_from(">H", font, 4)[0], 16)
        }
        self.substituted: set[bytes] = set()

    def install(self, raw: Any) -> None:
        kinds = dict(raw.FPDF_SYSFONTINFO._fields_)
        self._info = info = raw.FPDF_SYSFONTINFO()
        info.version = 1
        info.Release = kinds["Release"](lambda _this: None)
        info.EnumFonts = kinds["EnumFonts"](lambda _this, _mapper: None)
        info.MapFont = kinds["MapFont"](self._map)
        info.GetFont = kinds["GetFont"](lambda _this, _face: None)
        info.GetFontData = kinds["GetFontData"](self._data)
        info.GetFaceName = kinds["GetFaceName"](lambda _this, _font, _out, _size: 0)
        info.GetFontCharset = kinds["GetFontCharset"](lambda _this, _font: 0)
        info.DeleteFont = kinds["DeleteFont"](lambda _this, _font: None)
        raw.FPDF_SetSystemFontInfo(info)

    def _map(
        self, _this: Any, _weight: int, _it: int, _charset: int, _pitch: int, face: Any, _ex: Any
    ) -> int | None:
        name = ctypes.string_at(face) if face else b""
        if is_standard(name):
            return None  # PDFium's built-in version
        self.substituted.add(name)
        return 1

    def _data(self, _this: Any, _font: Any, table: int, out: Any, size: int) -> int:
        """Whole file for table 0, else one table; 0 when it does not exist."""
        whole = (0, len(self._font))
        offset, length = whole if table == 0 else self._tables.get(struct.pack(">I", table), (0, 0))
        if out and length and size >= length:
            ctypes.memmove(out, ctypes.addressof(self._font) + offset, length)
        return int(length)


def _images(c: Any, count: Any, get: Any, parent: Any) -> Iterator[Any]:
    for i in range(count(parent)):
        item = get(parent, i)
        kind = c.FPDFPageObj_GetType(item)
        if kind == c.FPDF_PAGEOBJ_IMAGE:
            yield item
        elif kind == c.FPDF_PAGEOBJ_FORM:
            yield from _images(c, c.FPDFFormObj_CountObjects, c.FPDFFormObj_GetObject, item)


def unreadable_images(c: Any, page: Any) -> int:
    """PDFium skips an image it cannot decode (corrupt, or too large for the memory limit) and
    still reports success, so a broken scan would look like a blank page. Decoding each image
    again, while the page is still in memory, shows which ones failed."""
    failed = 0
    for image in _images(c, c.FPDFPage_CountObjects, c.FPDFPage_GetObject, page):
        bitmap = c.FPDFImageObj_GetBitmap(image)
        if bitmap:
            c.FPDFBitmap_Destroy(bitmap)
        else:
            failed += 1
    return failed


def _write(data: Any) -> None:
    view = memoryview(data)
    while view:
        view = view[os.write(1, view) :]


def _finish(status: int) -> int:
    _write(HEADER.pack(status, 0, 0, 0, 0))
    return 0


def main() -> int:
    page_number, memory_mb, cpu_s, max_pixels, max_side, dpi = (int(a) for a in sys.argv[1:])
    size = os.fstat(0).st_size
    # The input is a file-backed mapping; it does not count against the renderer's budget.
    pdf_probe.apply_limits(memory_mb * 1024 * 1024 + size, cpu_s, strict=True)

    import pypdfium2.raw as c

    fonts = FallbackFonts(FONT_FILE.read_bytes())
    fonts.install(c)
    view = mmap.mmap(0, size, access=mmap.ACCESS_COPY)
    data = (ctypes.c_ubyte * size).from_buffer(view)

    pdf_probe.lock_down(strict=True)
    # ---- untrusted bytes are parsed only below this line ----
    pdf = c.FPDF_LoadMemDocument64(data, size, None)
    if not pdf:
        locked = c.FPDF_GetLastError() in (c.FPDF_ERR_PASSWORD, c.FPDF_ERR_SECURITY)
        return _finish(ENCRYPTED if locked else MALFORMED)
    if c.FPDF_GetSecurityHandlerRevision(pdf) != -1:  # same policy as the upload probe
        return _finish(ENCRYPTED)
    if not 1 <= page_number <= c.FPDF_GetPageCount(pdf):
        return _finish(NO_PAGE)
    # Form fields are drawn only through a form environment. No callbacks are set, and this
    # PDFium build has no JavaScript engine, so nothing in the document can run.
    form_info = c.FPDF_FORMFILLINFO(version=1)
    form = c.FPDFDOC_InitFormFillEnvironment(pdf, form_info)
    if not form:
        return 1
    page = c.FPDF_LoadPage(pdf, page_number - 1)
    if not page:
        return _finish(MALFORMED)
    target = target_size(
        c.FPDF_GetPageWidthF(page),
        c.FPDF_GetPageHeightF(page),
        dpi=dpi,
        max_pixels=max_pixels,
        max_side=max_side,
    )
    if target is None:
        return _finish(MALFORMED)
    width, height = target
    bitmap = c.FPDFBitmap_CreateEx(width, height, c.FPDFBitmap_BGR, None, 0)
    if not bitmap or not c.FPDFBitmap_FillRect(bitmap, 0, 0, width, height, 0xFFFFFFFF):
        return 1
    # Reversed byte order: the BGR bitmap holds RGB.
    flags = c.FPDF_ANNOT | c.FPDF_REVERSE_BYTE_ORDER
    c.FPDF_RenderPageBitmap(bitmap, page, 0, 0, width, height, 0, flags)
    c.FPDF_SetFormFieldHighlightAlpha(form, 0)  # the values, not an editor's coloured boxes
    c.FPDF_FFLDraw(form, bitmap, page, 0, 0, width, height, 0, flags)
    stride = c.FPDFBitmap_GetStride(bitmap)
    pixels = memoryview(
        (ctypes.c_ubyte * (stride * height)).from_address(
            ctypes.cast(c.FPDFBitmap_GetBuffer(bitmap), ctypes.c_void_p).value or 0
        )
    )
    most = 0xFFFF
    fonts_count, images_count = len(fonts.substituted), unreadable_images(c, page)
    _write(HEADER.pack(OK, width, height, min(fonts_count, most), min(images_count, most)))
    for y in range(height):
        _write(pixels[y * stride : y * stride + width * 3])
    return 0


if __name__ == "__main__":
    # os._exit: no interpreter teardown (and no PDFium destructors) after parsing.
    code = 1
    try:
        code = main()
    finally:
        os._exit(code)
