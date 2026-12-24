"""Generated PDFs for the page renderer, and a decoder for the PNGs it returns."""

from __future__ import annotations

import struct
import zlib

from tests.pdf_fixtures import _build

HINDI = "नीति अवकाश"


def _stream(data: bytes, extra: bytes = b"") -> bytes:
    return b"<< /Length %d %s>>\nstream\n" % (len(data), extra) + data + b"\nendstream"


def page_pdf(
    content: bytes,
    *objects: bytes,
    box: bytes = b"0 0 612 792",
    resources: bytes = b"",
    page: bytes = b"",
    catalog: bytes = b"",
) -> bytes:
    """One page. ``objects`` are numbered from 5."""
    return _build(
        [
            b"<< /Type /Catalog /Pages 2 0 R " + catalog + b">>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /Contents 4 0 R /MediaBox [" + box + b"] "
            b"/Resources << " + resources + b" >> " + page + b">>",
            _stream(content),
            *objects,
        ]
    )


def colour_pages(*rgb: bytes) -> bytes:
    """One page per colour (``b"1 0 0"``), completely filled."""
    count = len(rgb)
    kids = b" ".join(b"%d 0 R" % (3 + 2 * i) for i in range(count))
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [" + kids + b"] /Count %d >>" % count,
    ]
    for i, colour in enumerate(rgb):
        objects += [
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 100 100] /Contents %d 0 R >>"
            % (4 + 2 * i),
            _stream(colour + b" rg 0 0 100 100 re f"),
        ]
    return _build(objects)


def standard_font_pdf(name: bytes = b"Helvetica") -> bytes:
    return page_pdf(
        b"BT /F1 40 Tf 20 60 Td (Leave Policy 12) Tj ET",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /" + name + b" >>",
        resources=b"/Font << /F1 5 0 R >>",
    )


def missing_font_pdf(text: str = HINDI, name: bytes = b"Mangal", flags: int = 4) -> bytes:
    """Composite font that is not embedded: only a name and a ToUnicode map."""
    codes = sorted({ord(ch) for ch in text})
    cmap = (
        b"/CIDInit /ProcSet findresource begin 12 dict begin begincmap /CMapName /X def "
        b"/CMapType 2 def 1 begincodespacerange <0000> <FFFF> endcodespacerange "
        + b"%d beginbfchar " % len(codes)
        + b" ".join(b"<%04x> <%04x>" % (c, c) for c in codes)
        + b" endbfchar endcmap end end"
    )
    return page_pdf(
        b"BT /F1 40 Tf 20 60 Td <" + text.encode("utf-16-be").hex().encode() + b"> Tj ET",
        b"<< /Type /Font /Subtype /Type0 /BaseFont /" + name + b" /Encoding /Identity-H "
        b"/DescendantFonts [6 0 R] /ToUnicode 8 0 R >>",
        b"<< /Type /Font /Subtype /CIDFontType2 /BaseFont /" + name + b" /CIDSystemInfo "
        b"<< /Registry (Adobe) /Ordering (Identity) /Supplement 0 >> /DW 600 "
        b"/FontDescriptor 7 0 R >>",
        b"<< /Type /FontDescriptor /FontName /"
        + name
        + b" /Flags %d " % flags
        + b"/FontBBox [0 -300 1000 1000] /ItalicAngle 0 /Ascent 900 /Descent -300 "
        b"/CapHeight 700 /StemV 80 >>",
        _stream(cmap),
        resources=b"/Font << /F1 5 0 R >>",
    )


def form_pdf(*, stored_appearance: bool) -> bytes:
    """A filled text field and no other content."""
    look = b"/AP << /N 7 0 R >> " if stored_appearance else b""
    return page_pdf(
        b" ",
        b"<< /Type /Annot /Subtype /Widget /FT /Tx /T (n) /V (Leave 42) /DA (/Helv 24 Tf 0 g) "
        b"/Rect [20 40 300 100] /F 4 " + look + b">>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        _stream(
            b"BT /F1 30 Tf 10 20 Td (Filled in) Tj ET",
            b"/Type /XObject /Subtype /Form /BBox [0 0 280 60] "
            b"/Resources << /Font << /F1 6 0 R >> >> ",
        ),
        page=b"/Annots [5 0 R] ",
        catalog=b"/AcroForm << /Fields [5 0 R] /DA (/Helv 0 Tf 0 g) "
        b"/DR << /Font << /Helv 6 0 R >> >> >> ",
    )


def image_pdf(data: bytes, kind: bytes, *, nested: bool = False) -> bytes:
    """A page showing one image; ``nested`` puts it inside a form object."""
    image = _stream(data, b"/Type /XObject /Subtype /Image " + kind + b" ")
    draw = b"612 0 0 792 0 0 cm /I Do"
    if not nested:
        return page_pdf(draw, image, resources=b"/XObject << /I 5 0 R >>")
    form = (
        b"/Type /XObject /Subtype /Form /BBox [0 0 612 792] "
        b"/Resources << /XObject << /I 6 0 R >> >> "
    )
    return page_pdf(b"/F Do", _stream(draw, form), image, resources=b"/XObject << /F 5 0 R >>")


def scan_pdf(width: int, height: int, *, nested: bool = False) -> bytes:
    """A dark RGB image filling the page, like a scan."""
    packer = zlib.compressobj(9)
    row = b"\0" * width * 3
    data = b"".join(packer.compress(row) for _ in range(height)) + packer.flush()
    kind = b"/Width %d /Height %d /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /FlateDecode"
    return image_pdf(data, kind % (width, height), nested=nested)


def image_bomb() -> bytes:
    """About 3 MB that decode to 2.7 GB."""
    return scan_pdf(30_000, 30_000)


def form_bomb(depth: int = 12, width: int = 10) -> bytes:
    """Nested form objects: ``width ** depth`` drawing operations from about 3 KB."""
    objects = []
    for i in range(depth):
        last = i == depth - 1
        objects.append(
            _stream(
                b"0 0 9 9 re f" if last else b"/X Do " * width,
                b"/Type /XObject /Subtype /Form /BBox [0 0 612 792] /Resources << "
                + (b"" if last else b"/XObject << /X %d 0 R >> " % (6 + i))
                + b">> ",
            )
        )
    return page_pdf(b"/X Do", *objects, resources=b"/XObject << /X 5 0 R >>")


def decode_png(png: bytes) -> tuple[int, int, bytes]:
    """(width, height, RGB) of a PNG exactly as the renderer writes them; anything else fails."""
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    at, chunks = 8, []
    while at < len(png):
        size = struct.unpack_from(">I", png, at)[0]
        kind, data = png[at + 4 : at + 8], png[at + 8 : at + 8 + size]
        assert struct.unpack_from(">I", png, at + 8 + size)[0] == zlib.crc32(kind + data)
        chunks.append((kind, data))
        at += 12 + size
    assert [k for k, _ in chunks] == [b"IHDR", b"IDAT", b"IEND"]
    width, height, *rest = struct.unpack(">IIBBBBB", chunks[0][1])
    assert rest == [8, 2, 0, 0, 0]
    raw, step = zlib.decompress(chunks[1][1]), width * 3 + 1
    assert len(raw) == step * height
    assert not any(raw[::step])  # filter type 0 on every row
    return width, height, b"".join(raw[y * step + 1 : (y + 1) * step] for y in range(height))
