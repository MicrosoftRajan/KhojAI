"""Tables and charts as rows of labelled cells.

Every cell is written as ``Column: value``, so each chunk of a long table can be understood
alone and no value is ever separated from its column. Splits happen between rows; a row that
is too long on its own splits between cells and repeats its row label.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

from app.db.repositories.indexing import SourceRef
from app.schemas.extraction import ChartData, TableData
from app.services.chunking.base import ChunkLimits, Element
from app.services.chunking.normalise import clean_line, clean_text, split_text

UNREADABLE = "(unreadable)"  # the provider could not read this chart value

Cost = Callable[[str], int]


@dataclass(frozen=True)
class Row:
    ref: SourceRef
    cells: tuple[tuple[str, str], ...]  # (label, text), without empty cells
    name: str = ""  # a chart series; tables use their first cell


@dataclass
class Grid:
    """A table (possibly continued over several pages) or a chart."""

    title: str  # "Table" or "Chart"
    caption: str
    rows: list[Row]
    notes: list[str] = field(default_factory=list)  # text that belongs to no row
    columns: list[str] = field(default_factory=list)
    elements: list[Element] = field(default_factory=list)
    captions: list[Element] = field(default_factory=list)  # separate caption elements


@dataclass(frozen=True)
class GridPiece:
    text: str
    refs: tuple[SourceRef, ...]


def _rows(element: Element, data: TableData, columns: list[str]) -> list[Row]:
    return [
        Row(
            SourceRef(element.id, index, index),
            tuple(
                (label, value)
                for label, cell in zip(columns, row, strict=True)
                if (value := clean_line(cell))
            ),
        )
        for index, row in enumerate(data.rows)
    ]


def table_grid(element: Element, data: TableData) -> Grid:
    columns = [clean_line(c) for c in data.columns]
    rows = _rows(element, data, columns)
    caption = clean_line(data.caption or "")
    return Grid("Table", caption, rows, columns=columns, elements=[element])


def continue_table(grid: Grid, element: Element, data: TableData) -> bool:
    """Append a table that carries on from the previous page. Requires the same number of
    columns, and a header that is repeated or missing."""
    columns = [clean_line(c) for c in data.columns]
    caption = clean_line(data.caption or "")
    if (
        grid.title != "Table"
        or element.page_number != grid.elements[-1].page_number + 1
        or len(columns) != len(grid.columns)
        or (data.header_rows > 0 and columns != grid.columns)
        or (caption and caption != grid.caption)
    ):
        return False
    grid.rows += _rows(element, data, grid.columns)
    grid.elements.append(element)
    return True


def chart_grid(element: Element, data: ChartData) -> Grid:
    ref = SourceRef(element.id)
    rows = []
    for series in data.series:
        name = clean_line(series.name)
        points = (
            (clean_line(label), clean_line(value) if value is not None else UNREADABLE)
            for label, value in series.points
        )
        cells = tuple((label, value) for label, value in points if label or value)
        if name or cells:
            rows.append(Row(ref, cells, name))
    description, text = clean_text(data.description or ""), clean_text(element.text)
    notes = [description] if description else []
    if text and text not in description:
        notes.append(text)
    return Grid("Chart", clean_line(data.caption or ""), rows, notes, elements=[element])


def clip(text: str, limit: int, cost: Cost) -> str:
    """``text``, or its beginning followed by "…"."""
    if cost(text) <= limit:
        return text
    return split_text(text, lambda t: cost(t + "…") <= limit)[0] + "…"


def _cell(label: str, text: str) -> str:
    return f"{label}: {text}" if label else text


def split_grid(grid: Grid, header: str, cost: Cost, limits: ChunkLimits) -> list[GridPiece]:
    """Chunk bodies in order. ``header`` is the section line they will be placed under."""
    whole = tuple(SourceRef(e.id) for e in grid.elements)
    caption = clip(grid.caption, limits.header, cost) if grid.caption else ""
    prefix = f"{grid.title}: {caption}\n" if caption else f"{grid.title}\n"
    shown = {c: clip(c, limits.label, cost) if c else "" for c in grid.columns}

    # Text the rows will not show in full: a clipped caption or label, or an empty column.
    used = {label for row in grid.rows for label, _ in row.cells}
    notes = list(grid.notes)
    if caption != grid.caption:
        notes.insert(0, grid.caption)
    if any(c and (c not in used or shown[c] != c) for c in grid.columns):
        notes.append("Columns: " + "; ".join(c for c in grid.columns if c))

    def fits(body: str, limit: int = limits.target) -> bool:
        return cost(header + prefix + body) <= limit

    parts: list[GridPiece] = [
        GridPiece(text, whole) for note in notes for text in split_text(note, fits)
    ]
    for row in grid.rows:
        parts += [
            GridPiece(text, (row.ref,)) for text in _split_row(row, shown, fits, cost, limits)
        ]

    out: list[list[GridPiece]] = []
    body = ""
    for part in parts:
        joined = f"{body}\n{part.text}"
        if out and fits(joined):
            out[-1].append(part)
            body = joined
        else:
            out.append([part])
            body = part.text
    if len(out) > 1:
        tail = "\n".join(p.text for p in out[-1])
        merged = "\n".join(p.text for p in out[-2]) + "\n" + tail
        if cost(tail) < limits.minimum and fits(merged, limits.maximum):
            out[-2:] = [out[-2] + out[-1]]
    return [
        GridPiece(prefix + "\n".join(p.text for p in group), _merge(p.refs for p in group))
        for group in out
    ]


def _split_row(
    row: Row,
    shown: dict[str, str],
    fits: Callable[..., bool],
    cost: Cost,
    limits: ChunkLimits,
) -> list[str]:
    name = f"{row.name} — " if row.name else ""
    cells = [(shown[c] if c in shown else clip(c, limits.label, cost), v) for c, v in row.cells]
    line = name + "; ".join(_cell(c, v) for c, v in cells)
    if not line:
        return []
    # A chart's clipped point labels are first written out in full, like a table's columns.
    clipped = [
        full for (label, _), (full, _) in zip(cells, row.cells, strict=True) if label != full
    ]
    out = [
        t for full in dict.fromkeys(clipped) if full not in shown for t in split_text(full, fits)
    ]
    if fits(line, limits.maximum):
        return [*out, line]

    if row.name:
        label = clip(row.name, limits.label, cost)
        if label != row.name:
            out += split_text(row.name, fits)
        repeat = f"{label} — "
        current = repeat
    else:
        repeat = clip(_cell(*cells[0]), limits.label, cost) + "; "
        current = ""
    empty = current
    for label, value in cells:
        cell = _cell(label, value)
        joined = current + ("; " if current != empty else "") + cell
        if fits(joined):
            current = joined
            continue
        if current != empty:
            out.append(current)
        empty = current = repeat
        if fits(repeat + cell):
            current = repeat + cell
            continue
        start = repeat + (f"{label}: " if label else "")
        out += _split_value(value, start, fits)
    if current != empty:
        out.append(current)
    return out


def _split_value(value: str, start: str, fits: Callable[..., bool]) -> list[str]:
    def fits_after_start(text: str) -> bool:
        return fits(start + text)

    return [start + text for text in split_text(value, fits_after_start)]


def _merge(groups: Iterable[Iterable[SourceRef]]) -> tuple[SourceRef, ...]:
    """One reference per element, covering the first to the last row used from it."""
    merged: dict[uuid.UUID, SourceRef] = {}
    for refs in groups:
        for ref in refs:
            old = merged.get(ref.element_id)
            if old is None or old.row_start is None:
                merged[ref.element_id] = ref
            elif ref.row_end is not None:
                merged[ref.element_id] = SourceRef(ref.element_id, old.row_start, ref.row_end)
    return tuple(merged.values())
