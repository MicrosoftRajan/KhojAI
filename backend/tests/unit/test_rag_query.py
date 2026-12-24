"""Questions: cleaning, language and the terms for keyword search."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from app.db.models.indexing import SEARCH_VECTOR
from app.services.rag.query import (
    MAX_QUESTION_CHARS,
    MAX_TERMS,
    Language,
    QuestionError,
    Term,
    extract_terms,
    prepare,
)


def exact(text: str) -> list[tuple[str, ...]]:
    return [t.phrases for t in extract_terms(text) if t.exact]


def words(text: str) -> list[str]:
    return [t.phrases[0] for t in extract_terms(text) if not t.exact]


def test_the_question_is_cleaned_like_chunk_text_and_never_rewritten() -> None:
    raw = "  Kya\u202e  १२ दिन\u200b की\nछुट्टी  milegi?  "
    assert prepare(raw).text == "Kya १२ दिन की छुट्टी milegi?"
    # Joiners change how Hindi is written, and spelling mistakes are not ours to correct.
    assert prepare("क्\u200dष eligiblity").text == "क्\u200dष eligiblity"


@pytest.mark.parametrize("raw", ["", " \n", "???", "\u200b\u202e", "।"])
def test_a_question_without_content_is_refused(raw: str) -> None:
    with pytest.raises(QuestionError) as error:
        prepare(raw)
    assert error.value.code == "question_empty"


def test_a_long_question_is_refused_not_cut() -> None:
    assert len(prepare("अ" * MAX_QUESTION_CHARS).text) == MAX_QUESTION_CHARS
    with pytest.raises(QuestionError) as error:
        prepare("secret " * MAX_QUESTION_CHARS)
    assert (error.value.code, str(error.value)) == ("question_too_long",) * 2


@pytest.mark.parametrize(
    ("text", "language"),
    [
        ("What is the last date to apply?", Language.ENGLISH),
        ("Main eligibility criteria?", Language.ENGLISH),
        ("What does अवकाश mean?", Language.ENGLISH),
        ("12/04/2024?", Language.ENGLISH),
        ("आवेदन की अंतिम तिथि क्या है?", Language.HINDI),
        ("casual leave policy क्या है", Language.HINDI),
        ("छात्रवृत्ति राशि", Language.HINDI),
        ("chhutti kitni milegi", Language.HINGLISH),
        ("form ki last date", Language.ENGLISH),  # one weak word proves nothing
        ("form ki fees ka amount", Language.HINGLISH),
        ("धारा 80C ke tahat", Language.HINGLISH),
        ("ছুটি কত দিন", None),
        ("请假政策是什么", None),
    ],
)
def test_language(text: str, language: Language | None) -> None:
    assert prepare(text).language is language


@pytest.mark.parametrize(
    "amount",
    ["₹1,00,000", "Rs.1,00,000/-", "100000", "१,००,०००", "(1,00,000)", "INR100,000", "1,00,000."],
)
def test_an_amount_is_found_in_every_grouping(amount: str) -> None:
    assert [set(p) for p in exact(f"fee {amount} hai")] == [{"1 00 000", "100000", "100 000"}]


def test_decimals_are_kept_but_empty_ones_are_optional() -> None:
    assert set(exact("2500.50")[0]) == {"2500 50", "2 500 50"}
    assert set(exact("2500.00")[0]) == {"2500 00", "2500", "2 500 00", "2 500"}


@pytest.mark.parametrize("date", ["05-04-2024", "5/4/2024", "५.४.२०२४", "05.04.2024,"])
def test_a_date_is_the_same_day_with_any_separator_or_zero(date: str) -> None:
    assert [set(p) for p in exact(f"dated {date}")] == [{"05 04 2024", "5 4 2024"}]


def test_values_are_never_changed_into_others() -> None:
    assert exact("2,3,4,5") == [("2 3 4 5",)]  # a list, not 2345
    assert "04 05 2024" not in exact("05-04-2024")[0]  # day and month stay in place
    assert exact("0012345") == [("0012345",)]  # an identifier keeps its zeros
    assert exact("GR-A/2024") == [("GR A 2024",)]


def test_section_numbers_are_searched_with_their_label() -> None:
    assert exact("Section 12(3) kya hai") == [("section 12 3", "sec 12 3"), ("12 3",)]
    assert exact("धारा ८० में") == [("धारा 80",)]
    assert words("धारा ८० में") == ["धारा", "80"]
    # Without a label a small number or a year is an ordinary word.
    assert exact("within 30 days of 2024") == []
    assert words("within 30 days of 2024") == ["within", "30", "days", "2024"]


def test_stop_words_and_abbreviations() -> None:
    assert words("What is the leave policy, please?") == ["leave", "policy"]
    assert words("छुट्टी की नीति क्या है?") == ["छुट्टी", "नीति"]
    assert words("chhutti ka niyam kya hai") == ["chhutti", "niyam"]
    assert words("Does the IT Act apply?") == ["it", "act", "apply"]
    assert words("WHAT IS IT") == []


def test_terms_are_bounded_and_exact_ones_come_first() -> None:
    text = " ".join(f"word{chr(97 + i % 26)}{'x' * (i // 26)}" for i in range(80)) + " 1,00,000"
    terms = extract_terms(text)
    assert len(terms) == MAX_TERMS and terms[0].exact
    assert extract_terms("leave Leave LEAVE leave") == (Term(("leave",)),)


@pytest.mark.parametrize("text", ["a & b | !c <-> d:*", "'; DROP TABLE x; --", "\\ ' \" ( ) :*"])
def test_phrases_hold_no_query_syntax(text: str) -> None:
    for term in extract_terms(text):
        for phrase in term.phrases:
            assert phrase.replace(" ", "").isalnum()


def test_model_and_migration_agree_on_the_search_column() -> None:
    path = Path(__file__).parents[2] / "migrations/versions/0008_keyword_search.py"
    spec = importlib.util.spec_from_file_location("m0008", path)
    assert spec and spec.loader
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    assert migration.SEARCH_VECTOR == SEARCH_VECTOR
