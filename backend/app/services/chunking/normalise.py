"""Text clean-up, safe splitting, and detection of running headers and footers.

Stored elements are never changed; only the chunk text is normalised. Nothing is translated
or transliterated.
"""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from collections.abc import Callable, Iterator, Sequence

from app.db.models import ElementKind
from app.services.chunking.base import ChunkingError, Element

_JOINERS = "\u200c\u200d"  # they change how Devanagari conjuncts are written: keep them
# Invisible format characters that are nevertheless printed (Arabic-script number signs).
_VISIBLE_FORMAT = frozenset("\u0600\u0601\u0602\u0603\u0604\u0605\u06dd\u070f\u08e2")
# Unicode's Stream-Safe limit. Longer runs do not occur in text and make NFC very slow.
_MAX_COMBINING_RUN = 30


def _keep(ch: str) -> bool:
    category = unicodedata.category(ch)
    if category == "Cf":  # bidi overrides, zero-width spaces, invisible "tag" characters, ...
        return ch in _JOINERS or ch in _VISIBLE_FORMAT
    return category not in ("Cc", "Cs") or ch in "\n\t\r\v\f\x85"


def _strip_unsafe(text: str) -> str:
    out: list[str] = []
    run = 0
    for ch in text:
        if not _keep(ch):
            continue
        run = run + 1 if unicodedata.combining(ch) or ch in _JOINERS else 0
        if run <= _MAX_COMBINING_RUN:
            out.append(ch)
    return "".join(out)


def clean_text(text: str) -> str:
    """NFC, no control or invisible characters, single spaces, line breaks kept as ``\\n``."""
    if not text.isascii() or not text.isprintable():
        text = unicodedata.normalize("NFC", _strip_unsafe(text))
    lines = (" ".join(line.split()) for line in text.splitlines())
    return "\n".join(line for line in lines if line)


def clean_line(text: str) -> str:
    return " ".join(clean_text(text).split())


# ---------------------------------------------------------------- splitting -----------

# A danda always ends a sentence; Latin punctuation only before a space ("3.5" stays whole).
# Matching starts only at the first mark of a run and never backtracks: linear for "......".
_SENTENCE_END = re.compile(
    r"[।॥][\"'”’)\]]*+\s*+|(?<![.?!…])[.?!…]++[\"'”’)\]]*+\s++|\n"  # noqa: RUF001
)
_WORD = re.compile(r"\S+\s*")


def sentences(text: str) -> list[str]:
    """Slices of ``text`` that join back to exactly ``text``."""
    out, start = [], 0
    for match in _SENTENCE_END.finditer(text):
        out.append(text[start : match.end()])
        start = match.end()
    if start < len(text):
        out.append(text[start:])
    return out


def _may_cut(text: str, at: int) -> bool:
    """False inside a character cluster: before a vowel sign, or within a conjunct."""
    before, after = text[at - 1], text[at]
    return not (
        unicodedata.category(after).startswith("M")
        or after in _JOINERS
        or before in _JOINERS
        or unicodedata.combining(before) == 9  # virama: the next consonant belongs to it
    )


def _cut_word(word: str, fits: Callable[[str], bool]) -> Iterator[str]:
    """For text without spaces: the longest pieces that fit, cut between clusters."""
    start = 0
    while start < len(word):
        low, high = 0, min(len(word) - start, 8192)
        while low < high:
            middle = (low + high + 1) // 2
            if fits(word[start : start + middle]):
                low = middle
            else:
                high = middle - 1
        if low == 0:
            raise ChunkingError("chunk_over_limit")
        end = start + low
        if end < len(word):
            safe = next(
                (i for i in range(end, max(start, end - 64), -1) if _may_cut(word, i)), None
            )
            end = safe or end  # no boundary in 64 characters: not real text
        yield word[start:end]
        start = end


def split_exact(
    text: str, fits: Callable[[str], bool], lead_of: Callable[[Sequence[str]], str] | None = None
) -> list[tuple[str, str]]:
    """Split into ``(lead, piece)`` where ``lead + piece`` fits. The pieces join back to exactly
    the text, trailing spaces included; ``lead`` repeats the end of the previous piece
    (``lead_of`` its sentences) for context. Splits at sentences, then words, then character
    clusters."""
    out: list[tuple[str, str]] = []
    lead, current = "", list[str]()

    def flush() -> None:
        nonlocal lead, current
        if current:
            out.append((lead, "".join(current)))
            lead = lead_of(current) if lead_of else ""
            current = []

    def add(part: str) -> bool:
        nonlocal lead
        if fits(lead + "".join(current) + part):
            current.append(part)
            return True
        flush()
        for candidate in dict.fromkeys((lead, "")):
            if fits(candidate + part):
                lead = candidate
                current.append(part)
                return True
        return False

    for sentence in sentences(text):
        if add(sentence):
            continue
        for word in _WORD.findall(sentence):
            if not add(word):
                for piece in _cut_word(word, fits):
                    lead = ""
                    add(piece)
    flush()
    return out


def split_text(text: str, fits: Callable[[str], bool]) -> list[str]:
    """The pieces of ``split_exact`` without overlap, trimmed."""
    return [piece for _, raw in split_exact(text, fits) if (piece := raw.strip())]


# ---------------------------------------------------------------- running headers ------

_EDGE = 2  # first and last elements of a page that are looked at
_MIN_PAGES = 3
_PAGE_LABEL = re.compile(
    r"\b(?:page|pg\.?|p\.|पृष्ठ|पेज|पन्ना)\s*(?:no\.?|number|संख्या|सं\.?|क्र\.?)?\s*[:.–-]?\s*\d+"  # noqa: RUF001
    r"(?:\s*(?:of|/|का|में से)\s*\d+)?",
    re.IGNORECASE,
)
_ONLY_NUMBER = re.compile(r"[\W_]*(\d{1,5})[\W_]*")
_TEXT_KINDS = frozenset(
    {ElementKind.HEADING, ElementKind.PARAGRAPH, ElementKind.CAPTION, ElementKind.OTHER}
)


def _running_key(element: Element) -> str | None:
    """Equal for the same header or footer on different pages. Numbers count as page numbers
    only when labelled so, or when they stand alone and advance with the page: otherwise
    "Chapter 1", "Chapter 2" or a total at the end of each page would be lost."""
    text = clean_line(element.text).casefold()
    if not text or element.kind not in _TEXT_KINDS:
        return None
    alone = _ONLY_NUMBER.fullmatch(text)
    if alone and element.kind is not ElementKind.HEADING:
        return f"number{int(alone.group(1)) - element.page_number:+d}"
    return "text " + _PAGE_LABEL.sub("#", text)


def drop_running_text(elements: Sequence[Element], page_count: int) -> list[Element]:
    """Keep only the first occurrence of text repeated at page edges: at least 3 pages and at
    least half of all pages."""
    pages: dict[int, list[Element]] = defaultdict(list)
    for element in elements:
        pages[element.page_number].append(element)
    seen: dict[str, set[int]] = defaultdict(set)
    at_edge: dict[int, str] = {}
    for number, content in pages.items():
        for element in {id(e): e for e in (*content[:_EDGE], *content[-_EDGE:])}.values():
            if key := _running_key(element):
                seen[key].add(number)
                at_edge[id(element)] = key
    needed = max(_MIN_PAGES, -(-page_count // 2))
    running = {key for key, found in seen.items() if len(found) >= needed}
    kept, done = [], set[str]()
    for element in elements:
        key = at_edge.get(id(element))
        if key in running:
            if key in done:
                continue
            done.add(key)
        kept.append(element)
    return kept
