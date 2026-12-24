# Extraction contract: `document_elements.data`

What Phase 4's normaliser must write and what Phase 5's chunker may rely on. The models in [`backend/app/schemas/extraction.py`](../backend/app/schemas/extraction.py) are the authority. The normaliser must call `validate_element_data(kind, data)` before saving; the database only checks that `data` is an object of at most 1 MiB.

| Kind | `data` |
|---|---|
| `table` | Required, see below |
| `chart` | Optional, see below |
| Any other | Must be absent |

## Table

```json
{
  "caption": "Entitlement",
  "columns": ["Grade", "Days"],
  "rows": [["A", "12"], ["B", "10"]],
  "header_rows": 1
}
```

- **Rectangular:** every row has exactly one cell per column.
- **Merged cells are expanded:** each cell a span covered repeats the same text. `colspan` and `rowspan` are not accepted.
- **Header:** goes in `columns`, never in `rows`. Several header rows are joined with ` / `. `header_rows` is the number the source really had.
- **No header:** `header_rows` is 0 and every column label is `""`.
- **Cells are text exactly as printed** (`"₹ 1,000"`, `"१२"`), never numbers. An empty cell is `""`.
- **Limits:** 100 columns, 5,000 rows, 50,000 cells, 10,000 characters per cell.

## Chart

```json
{
  "caption": "Revenue",
  "description": "Bar chart of revenue by year",
  "series": [{"name": "Revenue", "points": [["2024", "₹ 1,000"], ["2025", null]]}]
}
```

- Each point is `[label, value]`, with the value as printed.
- `null` means the provider could not read the value. Values are never estimated.
- **Limits:** 50 series, 2,000 points per series.

## Invalid data

The normaliser stores the element's plain text as another kind instead of forcing it into this shape. All strings are untrusted document text. Validation errors never quote them.

**Not verified:** whether Patram's real output maps cleanly onto this contract. Its reference files have not been read yet. If they show that something is missing, change the contract before Phase 4 writes data.
