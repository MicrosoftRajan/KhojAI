# Question answering (Phase 6)

**Status:** milestone 6.1 only. Questions can be prepared and matched by keyword inside the backend. There is **no endpoint, semantic search, model call or answer yet**.

## A question

[`backend/app/services/rag/query.py`](../backend/app/services/rag/query.py) turns the raw text into three things:

| Result | How |
|---|---|
| Text | Cleaned like chunk text. At most 1,000 characters; longer is refused, never cut. Never rewritten, translated or corrected |
| Language | `en`, `hi`, `hinglish`, or none for other scripts. Decided by script and frequent small words. Chooses the answer language only, never what is searched |
| Terms | For keyword search only, at most 32 |

**Exact terms** are amounts, dates, identifiers, and numbers after a word like "Section" or "धारा". Their parts must be adjacent, and other printed forms of the *same* value also match:

| Question | Also finds |
|---|---|
| `₹1,00,000` | `100000`, `100,000`, `१,००,०००` |
| `5/4/2024` | `05-04-2024`, `०५.०४.२०२४` |
| `Section 12(3)` | `Sec. 12(3)` |

Day and month are never swapped. A small number or a year alone counts as an ordinary word, because too many passages contain it.

## Keyword search

[`backend/app/db/repositories/search.py`](../backend/app/db/repositories/search.py), in PostgreSQL, as the API's own role.

- **Column:** `document_chunks.search_vector` (migration `0008`). PostgreSQL computes it from the chunk text; no role can write it. Digits become Latin, punctuation becomes a space, invisible joiners disappear. `_words()` in `query.py` must treat text the same way.
- **What is searched:** live documents of the named workspace whose last index job in the active space is finished and still matches the newest extraction. Only chunks of that extraction and chunk profile count.
- **Isolation:** each query names the workspace *and* runs under row-level security.
- **Order:** exact terms, then number of other words, then frequency, then id.
- **Result:** ids only. The text is loaded separately.

## Speed

Measured on 25 December 2026 on the development Mac, with 100,000 made-up chunks of 150 words in one workspace (one query at a time, no other load):

| Question | Median | First run |
|---|---|---|
| An amount and two words | 0.9 s | 1.1 s |
| 4 words, two of them in every chunk | 2.7 s | 3.4 s |
| 32 words, the maximum | 1.6 s | 2.2 s |

The search reads every chunk of the searched documents, so time should grow with their number. A text index would not help as things are: PostgreSQL does not use one under row-level security, because the match operator is not "leakproof". The alternative is a reviewed `SECURITY DEFINER` function with a GIN index, to be decided when real workspaces get this large.

Repeat it with `PATRAMIQ_IT_TIMING=1 bash backend/scripts/run_integration_tests.sh tests/integration/test_keyword_search.py -k timing -s`.

## Limits

- A Hinglish question does not match Devanagari text (`chhutti`, `छुट्टी`), and spelling variants do not match each other (`हिंदी`, `हिन्दी`). That is left to semantic search.
- Dates and numbers in words are not converted.
- Punctuation is ignored, so `3; 12` in a list also matches a question for `3.12`.
- PostgreSQL's ranking ignores how rare a word is.
- **Search quality has not been measured.** That needs the reviewed dataset (milestone 6.6).
