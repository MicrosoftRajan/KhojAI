# Question answering (Phase 6)

**Status:** built and tested up to the endpoint (milestones 6.1 to 6.5), with a **fake language model** in every automated test. Not yet done: a call to the real model, any measurement of quality (6.6), and a run on really extracted documents (6.7, needs the Patram adapter).

```
question -> member? -> limits -> retrieve -> choose passages -> Claude -> check every claim
         -> still allowed? -> answer with page citations, or "not in the documents"
```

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

## Retrieval

[`backend/app/services/rag/retrieval.py`](../backend/app/services/rag/retrieval.py) runs both searches at the same time and merges them.

1. Under row-level security: which documents of the workspace are searchable? A requested id that is unknown, deleted or in another workspace gives the same 404.
2. Semantic search: the embedder turns the question into a vector, and Qdrant returns the 30 nearest chunks of those documents. Keyword search returns up to 30 as well.
3. Under row-level security again: the text of the hits is loaded from PostgreSQL. A hit counts only if it is a chunk of the document's current index in this workspace **and** Qdrant named the same document. Others are dropped and counted, before anything is ranked.
4. Reciprocal rank fusion, `Σ 1 / (60 + rank)`. The same text is returned once, even when several documents contain it. The best 20 remain; ties are ordered by id.

The score orders candidates. It is **not** a measure of relevance: something is always nearest, even when nothing answers the question.

| Problem | Result |
|---|---|
| Embedder or Qdrant down, or Qdrant refuses the token | 503 `search_unavailable`. Never silently keyword-only |
| Embedder runs another model than the active space, checked for every question | 503 |
| Keyword search exceeds the statement timeout (15 s) | 503 |
| Question longer than the model's 512 tokens | `question_too_long`, never cut |
| Document deleted, extracted anew, or access removed during the search | Its text is not returned |

The log has ids, counts and times only.

**Changing the model** also concerns the API: it needs `PATRAMIQ_EMBEDDING_MODEL` and a token for the new collection. Between `activate` and its restart, questions get a 503.

## Passages for the model

[`context.py`](../backend/app/services/rag/context.py) takes the best passages in order: at most 8 and 3,000 tokens, never cut. A passage is left out as redundant only if another contains it word for word, because "almost the same" may be two versions of a rule that differ in one digit. They are then put in reading order.

The model gets their text, labels for this request (`E1`, `D1`), the question and the answer language, all in one JSON object. **It gets no file names, ids, user or workspace names.** The fixed rules are in [`prompt.py`](../backend/app/services/rag/prompt.py).

`PATRAMIQ_ASK_MIN_SIMILARITY` stops a question before the model if nothing found is similar enough, unless a passage contains an exact amount, date or section number from the question. It has no default, because it must be calibrated; staging and production refuse to start without it.

## The model

[`services/llm/`](../backend/app/services/llm/) makes one call to Claude Opus 5.6 through Anthropic's SDK: no tools, no streaming, a JSON schema for the reply, 60 s per try, one retry.

- **Data:** the passages leave this system, and Anthropic keeps requests to this model for 30 days. Allowed so far: development with public or synthetic documents. `PATRAMIQ_LLM_REAL_DOCUMENTS_APPROVED` records the decision for real ones, and staging and production need it.
- **Refusals:** if the model declines, Anthropic runs the request again on another Claude model. `PATRAMIQ_LLM_REFUSAL_FALLBACK=false` switches that off.
- Only a normal end of the reply is used. A refusal, a cut-off or an invalid reply is an error.

**With Patram instead of Claude:** see [processing.md](processing.md#patram). The same checks apply to its answers.

**Setup for Claude:** run `bash backend/scripts/dev_bootstrap.sh`, put an API key into `infrastructure/secrets/patramiq_anthropic_api_key`, restart the API. Only the API container gets the key. Then try it with three small paid questions about made-up text:

```bash
docker compose -f infrastructure/docker-compose.yml exec api python scripts/check_llm.py
```

## Checks on the answer

The model returns claims, each with exact quotes. [`verify.py`](../backend/app/services/rag/verify.py) removes a claim unless **all** of this holds:

1. Every quote names a passage that was sent.
2. Every quote (8 to 500 characters) is in that passage, as whole words and whole numbers.
3. Every number, date, month and unit such as lakh in the claim is in its quotes. Digits, commas and common number words are treated alike.
4. Every link in the claim is in its quotes.

The answer is the remaining claims and nothing else. If some were removed, `incomplete` is true.

**Page:** the quote is looked up in the extracted element, or in the table rows, that the passage was made from. If several rows match, all their pages are named. If none does, the page range of the passage is given. The model never supplies a page.

**After the model has answered**, membership and every passage that was sent are checked again. If a document was deleted or extracted anew in the meantime, there is no answer.

**This proves that the quoted words are on that page. It does not prove that the quote means what the claim says.**

## No answer

An abstention is a normal reply (200) with a fixed sentence in the language of the answer:

| `reason` | Meaning |
|---|---|
| `not_indexed` | No searchable document |
| `no_results`, `low_relevance` | Nothing found, or nothing similar enough. The model was not asked |
| `insufficient_evidence` | The model found no answer in the passages |
| `unverified` | No claim passed the checks |
| `unsupported_language` | Neither Latin nor Devanagari script |

A failure of the model is a 503 `answer_unavailable`, never "not in the documents".

## Limits per user and workspace

| Limit | Default |
|---|---|
| Questions per user | 30 per hour, 2 at the same time |
| Tokens per workspace | 500,000 in the last 24 hours |
| Time for a question | 75 s |

[`0009_ask_usage.py`](../backend/migrations/versions/0009_ask_usage.py) checks and reserves in one locked step, so parallel questions cannot pass a limit together. A question reserves 20,000 tokens, which are replaced by the real number afterwards. If that is unknown, as after a crash or timeout, the reservation stays.

The table `ask_requests` holds who, when, model, outcome and tokens. **It never holds the question, the answer or a document id.** No role can read or write it directly. `scripts/purge_auth_events.py` deletes old rows.

## Speed

Measured on 25 December 2026 on the development Mac, with 100,000 made-up chunks of 150 words in one workspace (one query at a time, no other load):

| Question | Median | First run |
|---|---|---|
| An amount and two words | 0.9 s | 1.1 s |
| 4 words, two of them in every chunk | 2.7 s | 3.4 s |
| 32 words, the maximum | 1.6 s | 2.2 s |

The search reads every chunk of the searched documents, so time should grow with their number. A text index would not help as things are: PostgreSQL does not use one under row-level security, because the match operator is not "leakproof". The alternative is a reviewed `SECURITY DEFINER` function with a GIN index, to be decided when real workspaces get this large.

Repeat it with `PATRAMIQ_IT_TIMING=1 bash backend/scripts/run_integration_tests.sh tests/integration/test_keyword_search.py -k timing -s`.

### Questions while documents are being indexed

The embedder runs one batch at a time. A question goes ahead of waiting documents, but waits for the running batch. Measured on 25 December 2026 with the real E5 small model, 2 CPUs, on the development Mac, while batches of 16 texts followed each other without a pause:

| Load | Time to embed a question, median | Slowest |
|---|---|---|
| None | 5 ms | 8 ms |
| Texts of 214 tokens | 0.6 s | 0.8 s |
| Texts of 414 tokens | 1.7 s | 2.0 s |

The limit is 5 s per try, two tries (`PATRAMIQ_QUERY_EMBED_TIMEOUT_S`). A slower server needs a new measurement. The whole retrieval with real vectors has not been timed.

## Limits

- A Hinglish question does not match Devanagari text (`chhutti`, `छुट्टी`), and spelling variants do not match each other (`हिंदी`, `हिन्दी`). That is left to semantic search.
- Dates and numbers in words are not converted.
- Punctuation is ignored, so `3; 12` in a list also matches a question for `3.12`.
- PostgreSQL's ranking ignores how rare a word is.
- A correct claim is lost if it writes a number differently from the document, for example `2.5 lakh` for `ढाई लाख`.
- The lists of number words and months, like the other word lists, were written by an AI model and not reviewed by a Hindi speaker.
- A malicious document can still mislead about its own content.
- There is no reranker. The approved plan adds one only if measurements show a benefit.
- **Neither search nor answer quality has been measured.** That needs the reviewed dataset (milestone 6.6): [evaluation.md](evaluation.md).
