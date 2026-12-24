"""Retrieval metrics over ranked chunks, and bootstrap intervals. Pure functions.

A ranked chunk is given as the set of evidence pieces it contains. Evidence found twice counts
once, so splitting or repeating text cannot raise a score.
"""

from __future__ import annotations

import math
import random
from collections.abc import Sequence
from collections.abc import Set as AbstractSet

Found = Sequence[AbstractSet[int]]


def recall(ranked: Found, evidence: int, k: int) -> float:
    return len(set().union(*ranked[:k])) / evidence


def precision(ranked: Found, k: int) -> float:
    """Share of the first k places that hold any evidence. A missing place counts as wrong."""
    return sum(bool(r) for r in ranked[:k]) / k


def reciprocal_rank(ranked: Found, k: int) -> float:
    return next((1 / i for i, r in enumerate(ranked[:k], 1) if r), 0.0)


def _dcg(ranked: Found, k: int) -> float:
    seen: set[int] = set()
    total = 0.0
    for i, r in enumerate(ranked[:k], 1):
        total += len(r - seen) / math.log2(i + 1)
        seen |= r
    return total


def ndcg(ranked: Found, k: int, every: Found) -> float:
    """Gain is newly found evidence. ``every``: the evidence in each chunk of the corpus, from
    which the best possible order is built (greedily, hence the cap at 1)."""
    best: list[AbstractSet[int]] = []
    left = [set(r) for r in every if r]
    while left and len(best) < k:
        top = max(left, key=len)
        if not top:
            break
        best.append(top)
        left = [r - top for r in left]
    ideal = _dcg(best, k)
    return min(1.0, _dcg(ranked, k) / ideal) if ideal else 0.0


def auc(positive: Sequence[float], negative: Sequence[float]) -> float | None:
    """Chance that an answerable question scores higher than an unanswerable one."""
    if not positive or not negative:
        return None
    wins = sum((p > n) + 0.5 * (p == n) for p in positive for n in negative)
    return wins / (len(positive) * len(negative))


def mean(values: Sequence[float]) -> float:
    return math.fsum(values) / len(values)


def percentile(values: Sequence[float], q: float) -> float:
    """Nearest rank: always a value that was really measured."""
    ordered = sorted(values)
    return ordered[max(0, math.ceil(q * len(ordered)) - 1)]


def interval(values: Sequence[float], *, rounds: int = 2000, seed: int = 0) -> tuple[float, float]:
    """95% bootstrap interval of the mean. For differences, pass the per-question ones."""
    rng = random.Random(seed)  # noqa: S311  # repeatable on purpose
    means = [mean(rng.choices(values, k=len(values))) for _ in range(rounds)]
    return percentile(means, 0.025), percentile(means, 0.975)
