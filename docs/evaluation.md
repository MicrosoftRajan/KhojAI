# Retrieval evaluation (Phase 5, milestone 5.6)

**Status: no quality has been measured.** The tool is ready. It still needs a dataset checked by people and the model files.

```bash
cd backend
uv run python -m evaluation.run check   evaluation/sample
uv run python -m evaluation.run measure DATASET --model me5-small --split tune
uv run python -m evaluation.run measure DATASET --model me5-small --chunker fixed --split tune
uv run python -m evaluation.run compare BASELINE.json CANDIDATE.json
```

Reports go to `backend/evaluation/results/` (not in Git). Everything runs locally; nothing is sent anywhere. `--model fake` needs no files and only shows that the tool runs.

## Dataset

A folder with `manifest.json`, `documents.jsonl` and `queries.jsonl`. The rules are in `backend/evaluation/dataset.py`; `evaluation/sample` is an example.

- **Only public or synthetic documents.** Each one records its source and licence.
- **Evidence names an element and quotes it**, not a chunk, so it stays valid when chunking changes. `check` refuses a quote that is not in the element.
- **Hashes are pinned.** After an intended change, raise the version and run `seal`.
- **`split`:** `tune` for choosing settings, `test` only for the final comparison.

The bundled sample (6 documents, 33 questions) was **written by an AI model and not checked by people**. It cannot rank models.

**Needed before results count:** 60 documents, 300 questions (at least 25 in each of 9 categories, 50 without an answer), a third held out, two annotators. Set `human_reviewed` to `true` only then. Until everything is met, each report lists what is missing under `not_decision_grade`.

## What is measured

| Metric | Meaning |
|---|---|
| Recall@5, @10 | Share of the evidence found. A chunk counts only if it holds the quoted words |
| Precision@5 | Share of the first five chunks with evidence |
| MRR@10, nDCG@10 | How high the evidence ranks. Evidence found twice counts once |
| `no_answer_auc` | Chance that an answerable question scores higher than an unanswerable one. 0.5 is a coin flip |
| `lost_by_chunking` | Evidence no single chunk contains, whatever the model |
| `operation` | Failures, chunks per second, query time, peak memory of this machine |

Means come with 95% bootstrap intervals, for each category and language. Search is exact.

**Choosing a model:** `compare` works per question. Replace the baseline only if `better_overall` is true, `worse_languages` is empty, and the cost is acceptable.

**Comparing chunkers:** larger chunks return more text for the same number of results, which favours them. Compare average chunk sizes as well.

## Not covered

- Param2: needs its gated files and a GPU host. It has no entry in the model catalog yet.
- The approximate Qdrant index. Its results can only be equal to or worse than these.
- Isolation between workspaces. That is tested in `tests/integration/test_index_pipeline.py`.
- Agreement between annotators.
