"""Provider output -> validated elements in reading order.

HTML is parsed into plain text and tables. Tags that are not HTML ("<name>", MathML) are kept
as literal text, so what is stored is always text to display, never markup to run. The rule
for anything unexpected is to keep its text or to fail the page, never to lose it silently.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from html.parser import HTMLParser

from app.db.models import ElementKind
from app.db.repositories.processing import ElementData
from app.schemas.extraction import MAX_CELLS, MAX_COLUMNS, MAX_ROWS, validate_element_data
from app.services.chunking.normalise import clean_line, clean_text
from app.services.parsing.base import NormalisedPage, OutputFormat, ParsingError, ProviderPage

MAX_CONTENT = 200_000  # characters; also the database's limit for one element
MAX_ELEMENTS = 5_000
_MAX_DATA_BYTES = 1_000_000  # the database allows 1 MiB of JSON

_HEADINGS = {f"h{n}": n for n in range(1, 7)}
_BLOCKS = {
    "p", "div", "section", "article", "main", "header", "footer", "aside", "nav", "address",
    "blockquote", "pre", "figure", "figcaption", "center", "form", "fieldset", "legend",
    "details", "summary", "dl", "dt", "dd", "hr", "html", "body", "math",
}  # fmt: skip
_INLINE = {
    "a", "abbr", "b", "bdi", "bdo", "big", "cite", "code", "data", "del", "dfn", "em", "font",
    "i", "ins", "kbd", "label", "mark", "q", "s", "samp", "small", "span", "strike", "strong",
    "time", "tt", "u", "var", "wbr", "colgroup", "col", "button", "output", "meta", "link",
    "input", "br", "img", "sup", "sub",
}  # fmt: skip
_TABLE_PARTS = {"thead", "tbody", "tfoot", "tr", "td", "th", "caption"}
_LISTS = {"ul", "ol", "li"}
# Never document text. Without the end tag the rest of the page would be lost: that fails.
_DROPPED = {"script", "style", "head", "template", "iframe", "object", "svg", "noscript"}
_KNOWN = {*_HEADINGS, *_BLOCKS, *_INLINE, *_TABLE_PARTS, *_LISTS, *_DROPPED, "table"}
_KINDS = {"figcaption": ElementKind.CAPTION, "math": ElementKind.FORMULA}
_SPACE = re.compile(r"\s+")
_FENCE = re.compile(r"\A\s*```[a-zA-Z]*\n(.*)\n```\s*\Z", re.DOTALL)
_ROMAN = ((100, "c"), (90, "xc"), (50, "l"), (40, "xl"), (10, "x"), (9, "ix"), (5, "v"),
          (4, "iv"), (1, "i"))  # fmt: skip


def _fail(code: str) -> ParsingError:
    # Another try may give usable output: the model is not deterministic.
    return ParsingError(code, retryable=True)


def _marker(style: str, number: int) -> str:
    """The number a reader sees in front of an ordered list item."""
    if style in ("a", "A") and 1 <= number <= 26:
        letter = chr(ord("a") + number - 1)
        return letter if style == "a" else letter.upper()
    if style in ("i", "I") and 1 <= number <= 399:
        out = ""
        for value, sign in _ROMAN:
            while number >= value:
                out, number = out + sign, number - value
        return out if style == "i" else out.upper()
    return str(number)


def _int(value: str | None, default: int) -> int:
    text = (value or "").strip()
    return int(text) if text.isascii() and text.isdigit() and len(text) <= 6 else default


@dataclass
class _Cell:
    header: bool
    colspan: int
    rowspan: int  # 0: to the end of the table
    parts: list[str] = field(default_factory=list)
    text: str = ""


@dataclass
class _Table:
    caption: list[str] = field(default_factory=list)
    rows: list[list[_Cell]] = field(default_factory=list)
    head_rows: int = 0  # rows inside <thead>
    in_head: bool = False
    target: list[str] | None = None  # where text goes now
    nested: int = 0  # inner tables become text of the cell around them


def _expand(rows: Sequence[Sequence[_Cell]]) -> list[list[str]] | None:
    """Rectangular grid with merged cells repeated. None: too large for the contract."""
    if len(rows) > MAX_ROWS:
        return None
    grid: list[dict[int, str]] = [{} for _ in rows]
    cells = 0
    for y, row in enumerate(rows):
        x = 0
        for cell in row:
            while x in grid[y]:
                x += 1
            last = len(rows) if cell.rowspan == 0 else min(len(rows), y + cell.rowspan)
            cells += cell.colspan * (last - y)
            if x + cell.colspan > MAX_COLUMNS or cells > MAX_CELLS:
                return None
            for yy in range(y, last):
                for xx in range(x, x + cell.colspan):
                    grid[yy].setdefault(xx, cell.text)
            x += cell.colspan
    width = max((max(r) + 1 for r in grid if r), default=0)
    if width * len(rows) > MAX_CELLS:
        return None
    return [[r.get(x, "") for x in range(width)] for r in grid]


def _table_elements(table: _Table) -> tuple[list[ElementData], bool]:
    """The elements for one table, and whether it had to be stored as plain text."""
    rows, head = table.rows, table.head_rows
    for row in rows:
        for cell in row:
            cell.text = clean_text("".join(cell.parts))
    if not head:
        while head < len(rows) and rows[head] and all(c.header for c in rows[head]):
            head += 1
    caption = clean_line("".join(table.caption))
    if not any(cell.text for row in rows for cell in row):
        found = ElementData(ElementKind.CAPTION, caption)
        return ([found] if caption else []), False
    grid = _expand(rows)
    if grid is not None:
        columns = []
        for x in range(len(grid[0])):
            labels: list[str] = []
            for row_cells in grid[:head]:
                label = clean_line(row_cells[x])
                if label and label not in labels[-1:]:
                    labels.append(label)
            columns.append(" / ".join(labels))
        body = grid[head:]
        if not any(columns):
            head = 0
        data = {
            "caption": caption or None,
            "columns": columns,
            "rows": body,
            "header_rows": head,
        }
        try:
            validate_element_data("table", data)
            if len(json.dumps(data, ensure_ascii=False).encode()) <= _MAX_DATA_BYTES:
                return [ElementData(ElementKind.TABLE, data=data)], False
        except ValueError:
            pass
    lines = [" | ".join(clean_line(c.text) for c in row) for row in rows]
    text = "\n".join(([caption] if caption else []) + lines)
    return [ElementData(ElementKind.OTHER, text)], True


class _Reader(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.elements: list[ElementData] = []
        self.downgraded = 0
        self.dropping: list[str] = []
        self._parts: list[str] = []
        self._kind = ElementKind.PARAGRAPH
        self._level: int | None = None
        self._lists: list[tuple[str, int]] = []  # (style, next number); "" = unordered
        self._pre = 0
        self._table: _Table | None = None

    # ---- text --------------------------------------------------------------------------

    def _add(self, text: str) -> None:
        table = self._table
        if table is None:
            self._parts.append(text)
        elif table.target is not None:
            table.target.append(text)
        elif text.strip():
            table.caption.append(text)  # misplaced text inside a table: keep it

    def _flush(self) -> None:
        text = clean_text("".join(self._parts))
        self._parts.clear()
        if text:
            self._append(ElementData(self._kind, text, heading_level=self._level))

    def _append(self, element: ElementData) -> None:
        if len(self.elements) >= MAX_ELEMENTS:
            raise _fail("too_many_elements")
        if len(element.text) > MAX_CONTENT:  # NFC can make text slightly longer
            raise _fail("output_too_large")
        self.elements.append(element)

    def _start(self, kind: ElementKind, level: int | None = None) -> None:
        self._flush()
        self._kind, self._level = kind, level

    def _resume(self) -> None:
        """After a block: loose text belongs to the enclosing list, or is a paragraph."""
        self._start(ElementKind.LIST_ITEM if self._lists else ElementKind.PARAGRAPH)

    def handle_data(self, data: str) -> None:
        if not self.dropping:
            self._add(data if self._pre else _SPACE.sub(" ", data))

    # ---- tags --------------------------------------------------------------------------

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag not in ("br", "hr", "img", "input", "wbr", "col", "meta", "link"):
            self.handle_endtag(tag)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self.dropping:
            if tag == self.dropping[-1]:
                self.dropping.append(tag)
            return
        if tag not in _KNOWN:
            self._add(self.get_starttag_text() or "")  # printed text such as "<name>"
            return
        values = dict(attrs)
        if tag in _DROPPED:
            self.dropping.append(tag)
        elif tag in _INLINE:
            self._inline(tag, values)
        elif self._table is not None:
            self._table_start(tag, values)
        elif tag == "table":
            self._resume()
            self._table = _Table()
        elif tag in _HEADINGS:
            self._start(ElementKind.HEADING, _HEADINGS[tag])
        elif tag in _LISTS:
            self._list_start(tag, values)
        elif tag in _TABLE_PARTS:
            self._add("\n")  # a cell or row without a table: its text is kept
        else:
            self._pre += tag == "pre"
            if self._kind is ElementKind.LIST_ITEM and tag not in _KINDS:
                self._add("\n")
            else:
                self._start(_KINDS.get(tag, ElementKind.PARAGRAPH))

    def handle_endtag(self, tag: str) -> None:
        if self.dropping:
            if tag == self.dropping[-1]:
                self.dropping.pop()
            return
        if tag not in _KNOWN:
            self._add(f"</{tag}>")
        elif self._table is not None:
            self._table_end(tag)
        elif tag in _HEADINGS or tag == "li":
            self._resume()
        elif tag in ("ul", "ol"):
            self._flush()
            if self._lists:
                self._lists.pop()
            self._resume()
        elif tag in _BLOCKS:
            self._pre = max(0, self._pre - (tag == "pre"))
            if self._kind is ElementKind.LIST_ITEM:
                self._add("\n")
            else:
                self._resume()

    def _inline(self, tag: str, values: dict[str, str | None]) -> None:
        if tag == "br":
            self._add("\n")
        elif tag == "sup":
            self._add("^")  # 10<sup>2</sup> must not become 102
        elif tag == "sub":
            self._add("_")
        elif tag == "input" and values.get("type") in ("checkbox", "radio"):
            self._add("[x] " if "checked" in values else "[ ] ")
        elif tag == "input":
            self._add(f" {values.get('value') or ''} ")
        elif tag == "img" and (alt := clean_text(values.get("alt") or "")):
            if self._table is not None:
                self._add(f" {alt} ")
            else:
                kind, level = self._kind, self._level
                self._flush()
                self._append(ElementData(ElementKind.FIGURE, alt))
                self._kind, self._level = kind, level

    def _list_start(self, tag: str, values: dict[str, str | None]) -> None:
        self._start(ElementKind.LIST_ITEM)
        if tag == "ul":
            self._lists.append(("", 0))
        elif tag == "ol":
            self._lists.append((values.get("type") or "1", _int(values.get("start"), 1)))
        elif self._lists and self._lists[-1][0]:
            style, number = self._lists[-1]
            number = _int(values.get("value"), number)
            self._lists[-1] = (style, number + 1)
            self._parts.append(f"{_marker(style, number)}. ")

    def _table_start(self, tag: str, values: dict[str, str | None]) -> None:
        table = self._table
        if table is None:
            return
        if tag == "table":
            table.nested += 1
        if table.nested:
            self._add(" " if tag in ("td", "th") else "\n")
        elif tag == "thead":
            table.in_head = True
        elif tag in ("tbody", "tfoot"):
            table.in_head, table.target = False, None
        elif tag == "caption":
            table.target = table.caption
        elif tag == "tr":
            table.rows.append([])
            table.target = None
            # Only leading rows can be the header.
            if table.in_head and table.head_rows == len(table.rows) - 1:
                table.head_rows += 1
        elif tag in ("td", "th"):
            if not table.rows:
                table.rows.append([])
            colspan = max(1, _int(values.get("colspan"), 1))
            cell = _Cell(tag == "th", colspan, _int(values.get("rowspan"), 1))
            table.rows[-1].append(cell)
            table.target = cell.parts
        else:
            self._add("\n")

    def _table_end(self, tag: str) -> None:
        table = self._table
        if table is None:
            return
        if tag == "table":
            if table.nested:
                table.nested -= 1
                self._add("\n")
            else:
                self._close_table()
        elif table.nested:
            return
        elif tag in ("td", "th", "tr", "caption"):
            table.target = None
        elif tag == "thead":
            table.in_head = False
        elif tag in _BLOCKS or tag in _HEADINGS or tag == "li":
            self._add("\n")

    def _close_table(self) -> None:
        table, self._table = self._table, None
        if table is not None:
            found, downgraded = _table_elements(table)
            self.downgraded += downgraded
            for element in found:
                self._append(element)

    def finish(self) -> None:
        self.close()
        if self.dropping:
            raise _fail("output_malformed")
        self._close_table()
        self._flush()


def normalise_page(page: ProviderPage) -> NormalisedPage:
    """Raises ``ParsingError``. Pages reported as unreadable are the caller's to handle."""
    if not page.complete:
        raise _fail("output_truncated")
    if len(page.content) > MAX_CONTENT:
        raise _fail("output_too_large")
    content = page.content
    if fenced := _FENCE.match(content):
        content = fenced.group(1)
    if page.format is OutputFormat.TEXT:
        blocks = (clean_text(b) for b in re.split(r"\n[ \t]*\n", content.replace("\r\n", "\n")))
        found = [ElementData(ElementKind.PARAGRAPH, b) for b in blocks if b]
        if len(found) > MAX_ELEMENTS:
            raise _fail("too_many_elements")
        return NormalisedPage(found)
    reader = _Reader()
    reader.feed(content)
    reader.finish()
    return NormalisedPage(reader.elements, reader.downgraded)
