"""Decides what of a model's draft may be shown, and finds the page of every quote. Pure functions.

This proves that the quoted words are in the cited passage and that the claim's figures are in the
quotes. It does not prove that a quote implies its claim.
"""

from __future__ import annotations

import re
import unicodedata
import uuid
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from typing import Any

from app.db.repositories.search import SourceElement
from app.services.chunking.normalise import clean_line
from app.services.llm.base import Claim, Draft
from app.services.rag.context import Evidence
from app.services.rag.figures import unsupported

MIN_QUOTE, MAX_QUOTE = 8, 500
MAX_CLAIMS, MAX_CLAIM_CHARS, MAX_SUPPORT = 12, 600, 4
_LINK = re.compile(r"(?:\w+://|www\.)[^\s<>\"')]+", re.IGNORECASE)


# ---------------------------------------------------------------- quotes --------------


def _word_char(ch: str) -> bool:
    return unicodedata.category(ch)[0] in "LMN" or ch in "\u200c\u200d"


def _cuts(text: str, at: int) -> bool:
    """True if a boundary at ``at`` would split a word or a number such as ``1,00,000``."""
    if not 0 < at < len(text):
        return False
    before, after = text[at - 1], text[at]
    if _word_char(before) and _word_char(after):
        return True
    if after in ",./-" and before.isdigit():
        return at + 1 < len(text) and text[at + 1].isdigit()
    return before in ",./-" and after.isdigit() and at >= 2 and text[at - 2].isdigit()


def _occurrences(text: str, part: str) -> Iterator[int]:
    """Where ``part`` stands in ``text`` as whole words and whole numbers."""
    at = text.find(part) if part else -1
    while at >= 0:
        if not _cuts(text, at) and not _cuts(text, at + len(part)):
            yield at
        at = text.find(part, at + 1)


def contains(text: str, part: str) -> bool:
    return next(_occurrences(text, part), None) is not None


# ---------------------------------------------------------------- claims --------------


@dataclass(frozen=True)
class Quote:
    evidence: Evidence
    text: str  # normalised, and really in the passage


@dataclass(frozen=True)
class VerifiedClaim:
    text: str
    quotes: tuple[Quote, ...]


@dataclass(frozen=True)
class Verified:
    claims: list[VerifiedClaim] = field(default_factory=list)
    conflict: bool = False
    rejected: list[str] = field(default_factory=list)  # reason codes, for counting


def _check(claim: Claim, evidence: dict[str, tuple[Evidence, str]]) -> VerifiedClaim | str:
    text = clean_line(claim.text)
    if not any(ch.isalnum() for ch in text) or len(text) > MAX_CLAIM_CHARS:
        return "bad_claim"
    if not 1 <= len(claim.support) <= MAX_SUPPORT:
        return "no_support"
    quotes: dict[tuple[str, str], Quote] = {}
    for support in claim.support:
        # One bad reference is enough: the claim may rest on exactly that one.
        if support.evidence_id not in evidence:
            return "unknown_evidence"
        source, content = evidence[support.evidence_id]
        quote = clean_line(support.quote)
        if not MIN_QUOTE <= len(quote) <= MAX_QUOTE:
            return "quote_length"
        if not contains(content, quote):
            return "quote_not_found"
        quotes[source.id, quote] = Quote(source, quote)
    if unsupported(text, [q.text for q in quotes.values()]):
        return "figure_not_in_quote"
    if any(not any(link in q.text for q in quotes.values()) for link in _LINK.findall(text)):
        return "link_not_in_quote"
    return VerifiedClaim(text, tuple(quotes.values()))


def verify(draft: Draft, evidence: Sequence[Evidence]) -> Verified:
    if draft.status == "not_found":
        return Verified()
    known = {e.id: (e, clean_line(e.passage.content)) for e in evidence}
    claims: dict[str, VerifiedClaim] = {}
    rejected = ["too_many_claims"] * max(0, len(draft.claims) - MAX_CLAIMS)
    for claim in draft.claims[:MAX_CLAIMS]:
        result = _check(claim, known)
        if isinstance(result, str):
            rejected.append(result)
        else:
            claims.setdefault(result.text, result)
    kept = list(claims.values())
    passages = {q.evidence.id for c in kept for q in c.quotes}
    # One surviving side is not a conflict the reader could judge.
    conflict = draft.status == "conflict" and len(kept) >= 2 and len(passages) >= 2
    return Verified(kept, conflict, rejected)


# ---------------------------------------------------------------- pages ---------------


@dataclass(frozen=True)
class Place:
    page_start: int
    page_end: int
    element_id: uuid.UUID | None  # None: not exactly one element
    warnings: tuple[str, ...]


def _place(sources: Sequence[SourceElement]) -> Place:
    pages = [s.page_number for s in sources]
    elements = {s.element_id for s in sources}
    return Place(
        min(pages),
        max(pages),
        next(iter(elements)) if len(elements) == 1 else None,
        tuple(sorted({w for s in sources for w in s.warnings})),
    )


def _in_text(quote: str, sources: Sequence[SourceElement]) -> list[SourceElement]:
    """The element with the quote, or the neighbours it runs across, as at a page break."""
    texts = [(s, t) for s in sources if (t := clean_line(s.text))]
    for source, text in texts:
        if contains(text, quote):
            return [source]
    joined = " ".join(t for _, t in texts)
    at = next(_occurrences(joined, quote), None)
    if at is None:
        return []
    found, start = [], 0
    for source, text in texts:
        if start < at + len(quote) and at < start + len(text):
            found.append(source)
        start += len(text) + 1
    return found


def _values(data: Any) -> list[str]:
    if isinstance(data, str):
        return [t] if (t := clean_line(data)) else []
    if isinstance(data, dict):
        data = list(data.values())
    return [v for item in data for v in _values(item)] if isinstance(data, list) else []


def _in_grid(quote: str, sources: Sequence[SourceElement]) -> list[SourceElement]:
    """Tables and charts with every quoted cell in one of the rows the passage came from. A chunk
    prints a row as ``Column: value; Column: value``."""
    # The label may contain ": " itself, so every ending of a part may be the cell.
    parts = [
        [":".join(pieces[i:]).strip() for i in range(len(pieces))]
        for part in quote.split("; ")
        if (pieces := part.strip().split(":"))
    ]
    found = []
    for source in sources:
        data = source.data or {}
        rows = data.get("rows")
        if isinstance(rows, list):
            first = source.row_start or 0
            last = len(rows) - 1 if source.row_end is None else source.row_end
            groups = [_values(row) for row in rows[first : last + 1]]
            groups.append(_values([data.get("caption"), data.get("columns")]))
        else:
            groups = [_values(data)]
        if any(
            all(any(e and contains(value, e) for e in ends for value in cells) for ends in parts)
            for cells in groups
        ):
            found.append(source)
    return found


def locate(quote: Quote, sources: Sequence[SourceElement]) -> Place:
    """The exact page where possible, otherwise the pages of the whole passage: never a guess.
    If several rows on different pages match, all their pages are named."""
    found = _in_text(quote.text, sources) or _in_grid(quote.text, sources)
    if found:
        return _place(found)
    passage = quote.evidence.passage
    warnings = tuple(sorted({w for s in sources for w in s.warnings}))
    return Place(passage.page_start, passage.page_end, None, warnings)
