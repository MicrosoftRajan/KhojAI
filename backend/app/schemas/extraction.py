"""Contract for ``document_elements.data``: what extraction must emit and chunking may expect.

See docs/extraction-contract.md. The database only checks that the value is an object of at
most 1 MiB; the normaliser (Phase 4) must validate with ``validate_element_data`` before
saving. All strings are untrusted document text.
"""

from __future__ import annotations

from typing import Annotated, Any, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

MAX_COLUMNS = 100
MAX_ROWS = 5_000
MAX_CELLS = 50_000
MAX_SERIES = 50
MAX_POINTS = 2_000

Cell = Annotated[str, StringConstraints(max_length=10_000)]
Label = Annotated[str, StringConstraints(max_length=1_000)]


class _Contract(BaseModel):
    # hide_input: errors must never quote document text.
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, hide_input_in_errors=True)


class TableData(_Contract):
    """A rectangular grid. Merged cells are already expanded: every cell a span covered holds
    the same text. Header rows are not repeated in ``rows``."""

    caption: Label | None = None
    # One label per column, "" when unknown. Several header rows are joined with " / ".
    columns: list[Label] = Field(min_length=1, max_length=MAX_COLUMNS)
    rows: list[list[Cell]] = Field(max_length=MAX_ROWS)
    # Header rows the source really had; 0 = none, so ``columns`` must all be "".
    header_rows: int = Field(ge=0, le=10)

    @model_validator(mode="after")
    def _rectangular(self) -> Self:
        width = len(self.columns)
        if any(len(row) != width for row in self.rows):
            raise ValueError("every row must have one cell per column")
        if width * len(self.rows) > MAX_CELLS:
            raise ValueError("too many cells")
        if (self.header_rows == 0) != all(not c for c in self.columns):
            raise ValueError("columns must be labelled exactly when the table has a header")
        return self


# [label, value], the value as printed ("₹ 1,000", "12%"). None = the provider could not read
# it; never estimated. JSON has no tuples, hence not strict.
ChartPoint = Annotated[tuple[Label, Label | None], Field(strict=False)]


class ChartSeries(_Contract):
    name: Label = ""
    points: list[ChartPoint] = Field(max_length=MAX_POINTS)


class ChartData(_Contract):
    caption: Label | None = None
    description: Cell | None = None
    series: list[ChartSeries] = Field(default_factory=list, max_length=MAX_SERIES)


_MODELS: dict[str, type[TableData] | type[ChartData]] = {"table": TableData, "chart": ChartData}


def validate_element_data(kind: str, data: dict[str, Any] | None) -> TableData | ChartData | None:
    """Parsed data for a table or chart. A table needs data; a chart may have only text.
    Every other kind must have none. Raises ``ValueError`` without quoting content."""
    model = _MODELS.get(kind)
    if data is None:
        if kind == "table":
            raise ValueError("a table needs data")
        return None
    if model is None:
        raise ValueError("this kind of element cannot carry data")
    return model.model_validate(data)
