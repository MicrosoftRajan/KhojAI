# Chunking: profile `structure-v1`

How extracted elements become chunks. The code is [`backend/app/services/chunking/`](../backend/app/services/chunking/): a pure function without I/O, clock or randomness, so the same extraction always gives the same chunks. Input tables and charts follow the [extraction contract](extraction-contract.md).

## Limits

Counted with the pinned `intfloat/multilingual-e5-base` tokenizer. These are starting values, to be tuned in the evaluation (milestone 5.6).

| Limit | Tokens |
|---|---|
| Target | 320 |
| Maximum, including the section line | 448 |
| Minimum; smaller text joins a neighbour in the same section | 64 |
| Section line, and separately a table caption | 64 |
| Repeated column or row label | 32 |
| Overlap, inside one split paragraph only | 48 |

- A document may have at most 10,000 chunks. More fails with `too_many_chunks`.
- Text is never cut silently. A chunk that would exceed the maximum fails with `chunk_over_limit`.
- A chunk counts as at least one token per 16 characters, because a tokenizer may turn any amount of unknown script into one token.

## Rules

1. **Order:** page, then position in the page. A page break does not end a chunk.
2. **Headings** end the current chunk and become its first line, e.g. `Leave Policy > Casual Leave`. A path that is too long is shortened there, and the full heading is added as text. Headings without content are kept as text.
3. **Paragraphs** are packed up to the target. Longer ones split at `।`, `॥`, `.`, `?`, `!` or a line break, then between words, then between characters, but never before a vowel sign or inside a conjunct.
4. **Lists** split between items. The first item stays with the line before it when both fit in one chunk.
5. **Tables** are their own chunks and split between rows. The caption is repeated and every cell is written as `Column: value`. A row that is too long splits between cells and repeats its first cell. Empty cells are left out.
6. **Tables across pages** are joined only on consecutive pages, with nothing between them, the same number of columns, and a header that is repeated or missing.
7. **Charts** hold caption, description and printed values. A value the provider could not read is `(unreadable)`; nothing is estimated.
8. **Running headers and footers** are kept once. They must be among the first or last two elements of a page, on at least 3 pages and at least half of all pages.
9. **Malformed tables and charts** fall back to their plain text, or are skipped and counted. More than 20% skipped fails with `extraction_quality`.
10. **Clean-up:** Unicode NFC, single spaces, no control, bidi-override or other invisible characters. Zero-width joiners stay because Devanagari needs them. Nothing is translated or transliterated.

Stored elements are never changed. Each chunk lists the elements, and for tables the rows, it came from.

## Changing it

The profile name is stored with every chunk and is part of its id. Any change to rules, limits or tokenizer that changes the output needs a new `CHUNK_PROFILE`. `test_profile_output_is_pinned` fails as a reminder.

## Tokenizer file

The application never downloads it. Fetch it once by hand (17 MB, no model weights); the script checks the pinned revision, size and SHA-256:

```bash
cd backend && uv run python scripts/fetch_model.py
```

Without the file, the tests that need it are skipped. CI does not have it.
