"""Numbers, dates and amounts in a text, in a form that can be compared. Pure functions.

Errs towards "different": a wrong amount shown as verified is worse than a correct claim dropped.
"""

from __future__ import annotations

import re

_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")


def _table(text: str) -> dict[str, str]:
    """``value: spelling spelling; ...`` as {spelling: value}."""
    return {
        word: value.strip()
        for entry in text.split(";")
        for value, words in [entry.split(":")]
        for word in words.split()
    }


# Without words that usually mean something else: one, एक, do, teen, che, sat, may, sau.
_NUMBER_WORDS = _table(
    "2: two दो; 3: three तीन; 4: four चार chaar; 5: five पांच पाँच paanch; 6: six छह छः; "
    "7: seven सात saat; 8: eight आठ aath; 9: nine नौ; 10: ten दस; 11: eleven ग्यारह gyarah; "
    "12: twelve बारह barah; 13: thirteen तेरह terah; 14: fourteen चौदह chaudah; "
    "15: fifteen पंद्रह पन्द्रह pandrah; 16: sixteen सोलह solah; 17: seventeen सत्रह satrah; "
    "18: eighteen अठारह atharah; 19: nineteen उन्नीस unnis; 20: twenty बीस bees; "
    "25: पच्चीस pachees; 30: thirty तीस tees; 40: forty चालीस chalis; 50: fifty पचास pachas; "
    "60: sixty साठ; 70: seventy सत्तर sattar; 80: eighty अस्सी assi; 90: ninety नब्बे nabbe; "
    "100: hundred सौ; half: half आधा aadha; 1.5: डेढ़ dedh; 2.5: ढाई dhai"
)
_SCALES = _table(
    "thousand: thousand हजार हज़ार hazaar hazar; lakh: lakh lakhs lac लाख; "
    "crore: crore crores करोड़ karod; million: million millions; billion: billion billions"
)
_MONTHS = _table(
    "january: january jan जनवरी; february: february feb फरवरी फ़रवरी; march: march मार्च; "
    "april: april apr अप्रैल; may: मई; june: june जून; july: july जुलाई; "
    "august: august aug अगस्त; september: september sept sep सितंबर सितम्बर; "
    "october: october oct अक्टूबर अक्तूबर; november: november nov नवंबर नवम्बर; "
    "december: december dec दिसंबर दिसम्बर"
)
_FIGURE = re.compile(
    r"(?P<date>(?<!\d)\d{1,2}([-/.])\d{1,2}\2(?:\d{4}|\d{2})(?!\d))"
    r"|(?P<number>\d{1,3}(?:,\d{2,3})*,\d{3}(?:\.\d+)?(?!\d)|\d+(?:\.\d+)?)"
    r"|(?P<word>[^\W\d_](?:[^\W\d_]|[\u0900-\u0963\u0971-\u097f])*)"
)


def _plain(number: str) -> str:
    """Without grouping, without a zero fraction, and ``05`` as ``5``."""
    whole, _, fraction = number.replace(",", "").partition(".")
    if len(whole) == 2:
        whole = whole.lstrip("0") or "0"
    return f"{whole}.{fraction}" if fraction.strip("0") else whole


def figures(text: str) -> list[tuple[str, str]]:
    """``(value, scale)`` for every figure: ``5 लाख`` is ``("5", "lakh")``.
    A date is one value: day, month and year must all agree. Month names count as well."""
    found: list[tuple[str, str]] = []
    after_number = -1  # end of the last number, to attach a scale word directly behind it
    folded = text.translate(_DIGITS).casefold()
    for match in _FIGURE.finditer(folded):
        if date := match["date"]:
            found.append(("/".join(str(int(p)) for p in re.split(r"[-/.]", date)), ""))
        elif number := match["number"]:
            found.append((_plain(number), ""))
            after_number = match.end()
        else:
            word = match["word"]
            if word in _SCALES:
                if after_number >= 0 and not folded[after_number : match.start()].strip():
                    found[-1] = (found[-1][0], _SCALES[word])
                else:
                    found.append(("", _SCALES[word]))
            elif word in _NUMBER_WORDS:
                found.append((_NUMBER_WORDS[word], ""))
                after_number = match.end()
            elif word in _MONTHS:
                found.append((_MONTHS[word], ""))
    return found


def unsupported(claim: str, quotes: list[str]) -> set[tuple[str, str]]:
    """Figures of a claim that no quote contains. ``5 lakh`` is also supported by a table row such
    as ``Amount (lakh): 5``, but a plain ``5`` is not supported by ``5 lakh``."""
    printed = [set(figures(q)) for q in quotes]
    return {
        (value, scale)
        for value, scale in figures(claim)
        if not any(
            (value, scale) in p or (scale and {(value, ""), ("", scale)} <= p) for p in printed
        )
    }
