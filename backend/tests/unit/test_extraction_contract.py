from __future__ import annotations

from typing import Any

import pytest

from app.schemas.extraction import ChartData, TableData, validate_element_data

TABLE: dict[str, Any] = {
    "caption": "अवकाश / Leave",
    "columns": ["Grade", "दिन"],
    "rows": [["A", "12"], ["B", ""]],
    "header_rows": 1,
}


def test_valid_table_and_chart_round_trip() -> None:
    table = validate_element_data("table", TABLE)
    assert isinstance(table, TableData)
    assert table.model_dump() == TABLE
    points = [["2024", "₹ 1,000"], ["2025", None]]
    data = {"caption": None, "description": "d", "series": [{"name": "s", "points": points}]}
    chart = validate_element_data("chart", data)
    assert isinstance(chart, ChartData)
    assert chart.model_dump(mode="json") == data


def test_headerless_table_has_blank_columns() -> None:
    validate_element_data("table", {**TABLE, "columns": ["", ""], "header_rows": 0})


@pytest.mark.parametrize(
    "change",
    [
        {"rows": [["CANARY"]]},  # ragged
        {"rows": [["CANARY", 12]]},  # numbers must stay as printed
        {"rows": [["CANARY", {"text": "x", "colspan": 2}]]},  # spans must be expanded
        {"header_rows": 0},  # labels without a header
        {"columns": ["", ""]},  # header without labels
        {"columns": [], "rows": []},
        {"CANARY": 1},
        {"rows": [["CANARY", "x" * 10_001]]},
        {"rows": [["a", "b"]] * 5_001},
        {"columns": ["c"] * 100, "rows": [["x"] * 100] * 501},
    ],
)
def test_invalid_tables_are_refused_without_quoting_cells(change: dict[str, Any]) -> None:
    with pytest.raises(ValueError) as exc:
        validate_element_data("table", {**TABLE, **change})
    # An unexpected key is part of the error's path; the logger drops it (test_logging.py).
    assert "CANARY" not in str(exc.value) or "CANARY" in change


def test_only_tables_and_charts_carry_data() -> None:
    assert validate_element_data("paragraph", None) is None
    assert validate_element_data("chart", None) is None
    with pytest.raises(ValueError, match="needs data"):
        validate_element_data("table", None)
    with pytest.raises(ValueError, match="cannot carry"):
        validate_element_data("paragraph", TABLE)
