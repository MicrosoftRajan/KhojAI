"""A question, prepared for retrieval. Pure functions: no I/O, no model.

The question itself is only cleaned, exactly like chunk text, and never rewritten, translated or
corrected. ``terms`` is a second, separate view of it for keyword search. The language decides in
which language to answer; it never restricts what is searched.
"""

from __future__ import annotations

import enum
import re
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass

from app.services.chunking.normalise import clean_line

MAX_QUESTION_CHARS = 1000
# Every term is compared with every searched chunk, so a long question must not cost more.
MAX_TERMS = 32


class QuestionError(ValueError):
    """``code`` is safe to return and log; the question is not part of the message."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class Language(enum.StrEnum):
    ENGLISH = "en"
    HINDI = "hi"
    HINGLISH = "hinglish"  # Hindi in Latin letters


@dataclass(frozen=True)
class Term:
    """Something to look for. ``phrases`` are spellings of the same thing: any one is enough, and
    the words of a phrase must be adjacent. Only letters, digits and single spaces."""

    phrases: tuple[str, ...]
    exact: bool = False  # an amount, date, identifier or section number


@dataclass(frozen=True)
class Question:
    text: str
    language: Language | None  # None: neither Latin nor Devanagari script
    terms: tuple[Term, ...]


def prepare(raw: str) -> Question:
    # Checked first: cleaning is linear, but there is no reason to clean a megabyte.
    if len(raw) > MAX_QUESTION_CHARS:
        raise QuestionError("question_too_long")
    text = clean_line(raw)
    if not any(ch.isalnum() for ch in text):
        raise QuestionError("question_empty")
    return Question(text, detect_language(text), extract_terms(text))


# ---------------------------------------------------------------- language ------------


def _set(words: str) -> frozenset[str]:
    return frozenset(words.split())


# Frequent words that show the grammar of a sentence, whatever its nouns are.
_HINDI = _set(
    "का की के को में से पर और या है हैं था थी थे हो होगा होगी होंगे क्या कब कहाँ कहां कैसे कौन कौनसा "
    "कौनसी कितना कितनी कितने क्यों किस किसे किसका किसकी जो यह वह ये वे इस उस इन उन एक ने भी ही तो तक "
    "लिए नहीं न मत कर करना करने करें किया दिया गया गयी गई जाता जाती जाते सकता सकती सकते चाहिए मुझे "
    "मेरा मेरी मेरे हम आप अगर बताओ बताइए बताएं"
)
# None of these is also an English word.
_HINGLISH = _set(
    "hai hain kya kab kahan kaise kaun kaunsa kaunsi kitna kitni kitne kyon kyun kyu nahi nahin "
    "chahiye milega milegi milenge milta milti hoga hogi honge hota hoti karna karne karein kiya "
    "diya gaya gayi jata jati sakta sakti sakte mujhe mera meri mere liye wala wali batao bataiye "
    "agar lekin kiska kiski kisko iska iski uska uski yeh woh"
)
# Also English words, abbreviations or names: one alone proves nothing.
_HINGLISH_WEAK = _set("ka ki ke ko se mein aur ya ho par tak bhi ek hum aap jo")
_HINDI_SHARE = 1 / 3


def _script(ch: str) -> str | None:
    if "\u0900" <= ch <= "\u097f" or "\ua8e0" <= ch <= "\ua8ff":
        return None if ch in "।॥" else "devanagari"
    if not unicodedata.category(ch).startswith("L"):
        return None
    return "latin" if unicodedata.name(ch, "").startswith(("LATIN", "FULLWIDTH LATIN")) else "other"


def detect_language(text: str) -> Language | None:
    scripts = [s for ch in text if (s := _script(ch))]
    devanagari, other = scripts.count("devanagari"), scripts.count("other")
    if other > len(scripts) / 2:
        return None
    words = {w.casefold() for w in _words(text)}
    if words & _HINDI or devanagari > len(scripts) * _HINDI_SHARE:
        return Language.HINDI
    weak = len(words & _HINGLISH_WEAK)
    if words & _HINGLISH or weak >= 2 or (weak and devanagari):
        return Language.HINGLISH
    return Language.ENGLISH


# ---------------------------------------------------------------- keyword terms -------

# Words that are in most questions and most chunks. Applied to questions only.
_STOP = (
    _HINDI
    | _HINGLISH
    | _HINGLISH_WEAK
    | _set(
        "a an the of in on at to for from by with and or is are was were be been do does did can "
        "could will would shall should may might must has have had i me my we our you your it its "
        "this that these those there what when where which who whom whose why how if as any some "
        "about into than then so not no please tell give show list rs"
    )
)

_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")
_JOINERS = str.maketrans("", "", "\u200c\u200d")
_CURRENCY = re.compile(r"^(?:rs|inr|रु|रू)\.?\s*(?=\d)", re.IGNORECASE)
# Plain, or grouped as in 1,00,000 or 100,000. A list such as "2,3,4" is not a number.
_NUMBER = re.compile(r"(\d+|\d{1,3}(?:,\d{2,3})*,\d{3})(\.\d+)?")
_DATE = re.compile(r"(\d{1,2})([-/.])(\d{1,2})\2(\d{4}|\d{2})")
_YEAR = re.compile(r"(?:19|20)\d\d")
# Printed forms of one label; the number after it is what makes it exact.
_LABELS = {
    form: group
    for group in (
        ("section", "sec"),
        ("article", "art"),
        ("paragraph", "para"),
        ("clause", "cl"),
        *(
            (label,)
            for label in _set(
                "rule chapter schedule annexure appendix form part table item point "
                "धारा नियम अनुच्छेद अध्याय खंड खण्ड अनुसूची परिशिष्ट प्रपत्र भाग तालिका "
                "dhara niyam adhyay anuchhed khand"
            )
        ),
    )
    for form in group
}


def _words(text: str) -> list[str]:
    """Letters, marks and digits; everything else separates. This is how ``search_vector`` sees
    text (migration 0008)."""
    text = text.translate(_JOINERS).translate(_DIGITS)
    return "".join(ch if unicodedata.category(ch)[0] in "LMN" else " " for ch in text).split()


def _phrase(text: str) -> str:
    return " ".join(_words(text))


def _grouped(digits: str, step: int) -> str:
    """``100000`` in groups: 2 gives ``1,00,000``, 3 gives ``100,000``."""
    head, groups = digits[:-3], [digits[-3:]]
    while head:
        groups.insert(0, head[-step:])
        head = head[:-step]
    return ",".join(groups)


def _spellings(value: str) -> Iterator[str]:
    """The same number or day as it may be printed. Never another value: day and month are not
    swapped and nothing is rounded."""
    yield value
    if number := _NUMBER.fullmatch(value):
        digits, decimals = number[1].replace(",", ""), number[2] or ""
        if len(digits) > 3 and not digits.startswith("0"):
            for whole in (digits, _grouped(digits, 2), _grouped(digits, 3)):
                yield whole + decimals
                if decimals.strip(".0") == "":
                    yield whole
    elif date := _DATE.fullmatch(value):
        day, month, year = date[1], date[3], date[4]
        yield f"{int(day)} {int(month)} {year}"
        yield f"{int(day):02} {int(month):02} {year}"


def _value(token: str) -> str | None:
    """The part of a token that holds a number or identifier, without currency and brackets."""
    token = _CURRENCY.sub("", token.strip("₹$€£\"'“”‘’([{<"))  # noqa: RUF001
    start, end = 0, len(token)
    while start < end and unicodedata.category(token[start])[0] not in "LMN":
        start += 1
    while end > start and unicodedata.category(token[end - 1])[0] not in "LMN":
        end -= 1
    token = token[start:end]
    return token if any(ch.isdigit() for ch in token) else None


def _is_exact(value: str) -> bool:
    """A plain small number or a year is in too many passages to count as exact by itself."""
    if value.isdigit():
        return len(value) > 3 and not _YEAR.fullmatch(value)
    return True


def _term(texts: Iterator[str] | list[str], *, exact: bool) -> Term:
    return Term(tuple(dict.fromkeys(p for t in texts if (p := _phrase(t)))), exact)


def extract_terms(text: str) -> tuple[Term, ...]:
    """Exact terms first, then the other words, without repetitions. Beyond ``MAX_TERMS`` words
    are left out of the keyword search; the semantic search still sees the whole question."""
    tokens = text.translate(_JOINERS).translate(_DIGITS).split()
    shouting = text.isupper()
    exact: list[Term] = []
    plain: list[Term] = []
    label: tuple[str, ...] | None = None
    for token in tokens:
        value = _value(token)
        if value and label:
            forms = [f"{form} {s}" for form in label for s in _spellings(value)]
            exact.append(_term(forms, exact=True))
        if value:
            (exact if _is_exact(value) else plain).append(
                _term(_spellings(value), exact=_is_exact(value))
            )
        else:
            for word in _words(token):
                # "IT Act", "WHO": an abbreviation is not the word it looks like.
                acronym = len(word) > 1 and word.isupper() and not shouting
                if word.casefold() not in _STOP or acronym:
                    plain.append(Term((word.casefold(),)))
        words = _words(token)
        label = _LABELS.get(words[-1].casefold()) if words and not value else None
    return tuple(dict.fromkeys(t for t in (*exact, *plain) if t.phrases))[:MAX_TERMS]
