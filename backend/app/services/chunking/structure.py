"""Structure-first chunking (profile ``structure-v1``). Rules: docs/chunking.md.

Text is packed inside one section up to a token target. Headings become the context line of
every chunk below them. Tables and charts are chunks of their own.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace

from app.db.models import ChunkKind, ElementKind
from app.db.repositories.indexing import ChunkData, SourceRef
from app.schemas.extraction import ChartData, TableData, validate_element_data
from app.services.chunking.base import ChunkingError, ChunkingResult, ChunkLimits, Element
from app.services.chunking.normalise import (
    clean_line,
    clean_text,
    drop_running_text,
    sentences,
    split_exact,
    split_text,
)
from app.services.chunking.tables import (
    Grid,
    chart_grid,
    clip,
    continue_table,
    split_grid,
    table_grid,
)
from app.services.chunking.tokens import TokenCounter, cost

_MAX_SKIPPED_SHARE = 0.2
_PATH_ENTRY_CHARS = 300  # stored section path; the full heading is always in a chunk's text
_GRID_KINDS = frozenset({ElementKind.TABLE, ElementKind.CHART})


@dataclass(eq=False)
class _Heading:
    level: int
    text: str
    ref: SourceRef
    pending: bool = True  # not in any chunk yet


@dataclass(frozen=True)
class _Unit:
    """Text that stays together. ``lead`` is repeated context, used only at a chunk's start."""

    text: str
    refs: tuple[SourceRef, ...]
    lead: str = ""
    separator: str = "\n"
    keep_with_previous: bool = False


@dataclass
class _Section:
    path: tuple[_Heading, ...] = ()
    header: str = ""  # context line including its trailing blank line, or ""
    units: list[_Unit] = field(default_factory=list)


def chunk_document(
    elements: Sequence[Element],
    page_count: int,
    counter: TokenCounter,
    limits: ChunkLimits | None = None,
) -> ChunkingResult:
    """``elements`` in reading order; ``page_count`` includes pages without content."""
    chunker = _Chunker(counter, limits or ChunkLimits())
    chunker.run(drop_running_text(elements, page_count))
    # Repeated headers count as read: only malformed content lowers the quality.
    if chunker.skipped > _MAX_SKIPPED_SHARE * len(elements):
        raise ChunkingError("extraction_quality")
    return ChunkingResult(chunker.chunks, chunker.skipped)


class _Chunker:
    def __init__(self, counter: TokenCounter, limits: ChunkLimits) -> None:
        self._counter = counter
        self._limits = limits
        self._headings: list[_Heading] = []
        self._section = _Section()
        self.chunks: list[ChunkData] = []
        self.skipped = 0

    def _cost(self, text: str) -> int:
        return cost(self._counter, text)

    # ---- walking the document ----------------------------------------------------------
    def run(self, elements: Sequence[Element]) -> None:
        grid: Grid | None = None
        for index, element in enumerate(elements):
            if element.kind is ElementKind.CAPTION:
                following = elements[index + 1 : index + 2]
                before_grid = bool(following) and following[0].kind in _GRID_KINDS
                if grid and not before_grid and self._attach_caption(grid, element):
                    continue
                if before_grid:
                    continue  # taken by the next element, below
            data = self._grid_data(element)
            if data is not None:
                if (
                    grid
                    and isinstance(data, TableData)
                    and elements[index - 1] is grid.elements[-1]
                    and continue_table(grid, element, data)
                ):
                    continue
                self._close_grid(grid)
                grid = (
                    table_grid(element, data)
                    if isinstance(data, TableData)
                    else chart_grid(element, data)
                )
                previous = elements[index - 1] if index else None
                if previous and previous.kind is ElementKind.CAPTION:
                    self._attach_caption(grid, previous)
                continue
            self._close_grid(grid)
            grid = None
            if element.kind in _GRID_KINDS and index:
                previous = elements[index - 1]
                if previous.kind is ElementKind.CAPTION:
                    self._text(previous)  # its table was unusable: keep the caption as text
            self._heading(element) if element.kind is ElementKind.HEADING else self._text(element)
        self._close_grid(grid)
        self._release(self._headings)
        self._flush()

    @staticmethod
    def _attach_caption(grid: Grid, caption: Element) -> bool:
        if grid.captions:
            return False
        text = clean_line(caption.text)
        if text and text != grid.caption:
            grid.caption = f"{grid.caption} — {text}" if grid.caption else text
        grid.captions.append(caption)
        return True

    def _grid_data(self, element: Element) -> TableData | ChartData | None:
        """Usable table or chart data. Otherwise the element's plain text is used, if any."""
        if element.kind not in _GRID_KINDS:
            return None
        try:
            data = validate_element_data(element.kind.value, element.data)
        except ValueError:
            data = None
            if not clean_text(element.text):
                self.skipped += 1
        if data is None and element.kind is ElementKind.CHART and clean_text(element.text):
            return ChartData()  # a chart may be described only in text
        return data

    def _heading(self, element: Element) -> None:
        text = clean_line(element.text)
        if not text:
            return
        level = element.heading_level or 1
        keep = next((i for i, h in enumerate(self._headings) if h.level >= level), None)
        if keep is not None:
            closed = self._headings[keep:]
            del self._headings[keep:]
            self._release(closed)
        self._headings.append(_Heading(level, text, SourceRef(element.id)))

    def _release(self, closed: Iterable[_Heading]) -> None:
        """Headings whose section had no content still have to be findable: they become text
        of the section around them."""
        waiting = [h for h in closed if h.pending]
        for heading in waiting:
            heading.pending = False
        if closed is self._headings:
            self._headings = [h for h in self._headings if h not in waiting]
        for heading in waiting:
            self._add(_Unit(heading.text, (heading.ref,)))

    def _text(self, element: Element) -> None:
        text = clean_text(element.text)
        if not text:
            return
        glued = element.kind is ElementKind.LIST_ITEM and not self._after_list_item
        self._add(_Unit(text, (SourceRef(element.id),), keep_with_previous=glued))
        self._after_list_item = element.kind is ElementKind.LIST_ITEM

    _after_list_item = False

    # ---- sections ----------------------------------------------------------------------
    def _open_section(self) -> tuple[SourceRef, ...]:
        """Make the current headings the current section. Returns the headings its context line
        shows for the first time; those it cannot show in full are added as text."""
        path = tuple(self._headings)
        if path != self._section.path:
            self._flush()
            header, visible = self._header(path)
            self._section = _Section(path, header)
        else:
            visible = set(path)
        new = [h for h in path if h.pending]
        for heading in new:
            heading.pending = False
        for heading in new:
            if heading not in visible:
                self._append(_Unit(heading.text, (heading.ref,)))
        return tuple(h.ref for h in new if h in visible)

    def _header(self, path: tuple[_Heading, ...]) -> tuple[str, set[_Heading]]:
        limit = self._limits.header
        for start in range(len(path)):
            line = ("… > " if start else "") + " > ".join(h.text for h in path[start:])
            if self._cost(line) <= limit:
                return f"{line}\n\n", set(path[start:])
        if not path:
            return "", set()
        return f"{clip(path[-1].text, limit, self._cost)}\n\n", set()

    def _add(self, unit: _Unit) -> None:
        shown = self._open_section()
        self._append(replace(unit, refs=shown + unit.refs), unit.refs)

    def _append(self, unit: _Unit, later_refs: tuple[SourceRef, ...] | None = None) -> None:
        """Add to the current section, split if too long. ``later_refs`` replace the unit's
        sources after the first piece."""
        section = self._section
        if self._cost(section.header + unit.text) <= self._limits.maximum:
            pieces = [("", unit.text)]
        else:
            pieces = split_exact(
                unit.text,
                lambda t: self._cost(section.header + t) <= self._limits.target,
                self._overlap,
            )
        separator = "\n"
        for number, (lead, raw) in enumerate(pieces):
            text = raw.rstrip()
            section.units.append(
                _Unit(
                    text,
                    unit.refs if number == 0 or later_refs is None else later_refs,
                    lead,
                    separator,
                    unit.keep_with_previous and number == 0,
                )
            )
            separator = raw[len(text) :]  # as in the source, if the pieces are joined again

    def _overlap(self, parts: Sequence[str]) -> str:
        """The last whole sentences, never the entire piece."""
        kept = ""
        for sentence in reversed(sentences("".join(parts))[1:]):
            if self._cost(sentence + kept) > self._limits.overlap:
                break
            kept = sentence + kept
        return kept if not kept or kept[-1].isspace() else kept + " "

    # ---- output ------------------------------------------------------------------------
    @staticmethod
    def _body(units: Sequence[_Unit]) -> str:
        text = units[0].lead + units[0].text
        return text + "".join(u.separator + u.text for u in units[1:])

    def _flush(self) -> None:
        section, limits = self._section, self._limits
        units, section.units = section.units, []

        def size(group: Sequence[_Unit]) -> int:
            return self._cost(section.header + self._body(group))

        groups: list[list[_Unit]] = []
        for unit in units:
            if not groups:
                groups.append([unit])
                continue
            current = groups[-1]
            joined = size([*current, unit])
            small = self._cost(self._body(current)) < limits.minimum
            if joined <= limits.target or (small and joined <= limits.maximum):
                current.append(unit)
            elif unit.keep_with_previous and size([current[-1], unit]) <= limits.maximum:
                # Keep a list with the line that introduces it.
                groups.append([current.pop(), unit])
                if not current:
                    del groups[-2]
            else:
                groups.append([unit])
        if len(groups) > 1:
            merged = groups[-2] + groups[-1]
            small = self._cost(self._body(groups[-1])) < limits.minimum
            if small and size(merged) <= limits.maximum:
                groups[-2:] = [merged]
        for group in groups:
            refs = [ref for unit in group for ref in unit.refs]
            self._emit(ChunkKind.TEXT, self._body(group), refs)

    def _close_grid(self, grid: Grid | None) -> None:
        if grid is None:
            return
        shown = self._open_section()
        self._flush()  # text before the table comes first
        self._after_list_item = False
        context = [SourceRef(c.id) for c in grid.captions]
        pieces = split_grid(grid, self._section.header, self._cost, self._limits)
        kind = ChunkKind.TABLE if grid.title == "Table" else ChunkKind.CHART
        if not pieces and (grid.caption or shown):
            text = f"{grid.title}: {grid.caption}" if grid.caption else grid.title
            self._emit(kind, text, [*shown, *context, *(SourceRef(e.id) for e in grid.elements)])
        for number, piece in enumerate(pieces):
            self._emit(kind, piece.text, [*(shown if number == 0 else ()), *context, *piece.refs])

    def _emit(self, kind: ChunkKind, body: str, refs: Iterable[SourceRef]) -> None:
        if len(self.chunks) >= self._limits.max_chunks:
            raise ChunkingError("too_many_chunks")
        content = self._section.header + body
        size = self._cost(content)
        if size > self._limits.maximum:
            raise ChunkingError("chunk_over_limit")  # never cut silently
        self.chunks.append(
            ChunkData(
                kind=kind,
                content=content,
                token_count=max(1, self._counter.count(content)),
                sources=list({ref.element_id: ref for ref in refs}.values()),
                section_path=[_shorten(h.text) for h in self._section.path],
            )
        )


def _shorten(text: str) -> str:
    if len(text) <= _PATH_ENTRY_CHARS:
        return text
    return split_text(text, lambda t: len(t) < _PATH_ENTRY_CHARS)[0] + "…"
