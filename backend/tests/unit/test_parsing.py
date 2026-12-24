"""Normaliser: untrusted provider HTML in, contract-valid elements out, no silent losses."""

from __future__ import annotations

import contextlib
import html
import json
import random
import time

import pytest

from app.db.models import ElementKind as K
from app.db.repositories.processing import ElementData
from app.schemas.extraction import validate_element_data
from app.services.parsing import normalise
from app.services.parsing.base import NormalisedPage, OutputFormat, ParsingError, ProviderPage
from app.services.parsing.fixture import FixtureParser
from app.services.parsing.normalise import normalise_page


def page(content: str) -> NormalisedPage:
    return normalise_page(ProviderPage(content))


def flat(content: str) -> list[tuple[str, str]]:
    return [(e.kind.value, e.text) for e in page(content).elements]


def table(content: str) -> dict[str, object]:
    (element,) = page(f"<table>{content}</table>").elements
    assert element.kind is K.TABLE and element.data is not None and element.text == ""
    return element.data


def test_blocks_in_reading_order() -> None:
    content = """<!DOCTYPE html><html><head><title>x</title></head><body>
    <h1>छुट्टी  नीति</h1><p>Leave\n policy &amp; rules</p>loose <b>text</b> here
    <h3>Casual</h3><ul><li>One</li><li><p>Two</p><p>more</p></li></ul>
    <figure><img src="x" alt="Office photo"><figcaption>Figure 1</figcaption></figure>
    <p>line<br>break</p></body></html>"""
    assert flat(content) == [
        ("heading", "छुट्टी नीति"),
        ("paragraph", "Leave policy & rules"),
        ("paragraph", "loose text here"),
        ("heading", "Casual"),
        ("list_item", "One"),
        ("list_item", "Two\nmore"),
        ("figure", "Office photo"),
        ("caption", "Figure 1"),
        ("paragraph", "line\nbreak"),
    ]
    assert [e.heading_level for e in page(content).elements][:4] == [1, None, None, 3]


def test_printed_list_numbers_are_kept() -> None:
    assert [t for _, t in flat("<ol start=4><li>a</li><li>b</li><li value=9>c</li></ol>")] == [
        "4. a", "5. b", "9. c",
    ]  # fmt: skip
    assert [t for _, t in flat("<ol type=a><li>x</li></ol><ol type=I><li>p</li><li>q</li></ol>")]
    assert flat("<ol type=I start=9><li>p</li><li>q</li></ol>")[0][1] == "IX. p"
    nested = "<ol><li>one<ul><li>inner</li></ul>tail</li><li>two</li></ol>"
    assert [t for _, t in flat(nested)] == ["1. one", "inner", "tail", "2. two"]


def test_meaning_of_marks_is_kept() -> None:
    assert flat("<p>10<sup>2</sup> H<sub>2</sub>O</p>") == [("paragraph", "10^2 H_2O")]
    boxes = '<p><input type="checkbox" checked>Yes <input type=checkbox />No <input value="42"></p>'
    assert flat(boxes) == [("paragraph", "[x] Yes [ ] No 42")]


def test_unknown_tags_are_printed_text() -> None:
    assert flat("<p>Dear <name of employee>, 3 < 5 & 7 > 6</p>") == [
        ("paragraph", "Dear <name of employee>, 3 < 5 & 7 > 6")
    ]
    ((kind, text),) = flat("<math><mfrac><mn>1</mn><mn>2</mn></mfrac></math>")
    assert kind == "formula" and "<mfrac>" in text  # not "12"


def test_active_content_is_dropped() -> None:
    bad = (
        "<p onclick=alert(1)>ok</p><script>alert('x')</script><style>p{}</style>"
        "<iframe src=//evil><p>inner</p></iframe><svg><svg></svg><text>t</text></svg><p>end</p>"
    )
    assert flat(bad) == [("paragraph", "ok"), ("paragraph", "end")]


@pytest.mark.parametrize("tag", ["script", "style", "iframe", "svg", "head"])
def test_unclosed_dropped_tag_fails_instead_of_losing_the_page(tag: str) -> None:
    with pytest.raises(ParsingError) as error:
        page(f"<p>a</p><{tag}><p>the rest of the page</p>")
    assert (error.value.code, error.value.retryable) == ("output_malformed", True)


# ---------------------------------------------------------------- tables --------------


def test_table_with_merged_cells() -> None:
    assert table(
        "<caption>Leave</caption><thead><tr><th rowspan=2>Grade</th><th colspan=2>Days</th></tr>"
        "<tr><th>Casual</th><th>Sick</th></tr></thead>"
        "<tbody><tr><td rowspan=2>A</td><td>१२</td><td>₹ 1,000</td></tr>"
        "<tr><td>10</td></tr></tbody>"
    ) == {
        "caption": "Leave",
        "columns": ["Grade", "Days / Casual", "Days / Sick"],
        "rows": [["A", "१२", "₹ 1,000"], ["A", "10", ""]],
        "header_rows": 2,
    }


def test_table_headers() -> None:
    assert table("<tr><th>A</th><th>B</th></tr><tr><th>r</th><td>1</td></tr>")["columns"] == [
        "A", "B",
    ]  # fmt: skip
    bare = table("<tr><td>1</td><td>2</td></tr>")
    assert (bare["columns"], bare["header_rows"], bare["rows"]) == (["", ""], 0, [["1", "2"]])
    empty_head = table("<thead><tr></tr><tr><th>A</th></tr></thead><tr><td>1</td></tr>")
    assert (empty_head["columns"], empty_head["rows"]) == (["A"], [["1"]])


def test_messy_tables_keep_their_text() -> None:
    messy = "stray<tr><td>a<p>b</p><td>c<table><tr><td>in<td>ner</table>d<tr><td>e"
    data = table(messy)
    assert data["caption"] == "stray"
    assert data["rows"] == [["a\nb", "c\nin ner\nd"], ["e", ""]]
    assert flat("<table><caption>Only a caption</caption></table>") == [
        ("caption", "Only a caption")
    ]
    assert flat("<table><tr><td> </td></tr></table>") == []
    assert flat("<td>no table</td>") == [("paragraph", "no table")]


@pytest.mark.parametrize(
    "rows",
    [
        "<tr>" + "<td>x1</td>" * 101 + "</tr>",
        "<tr><td colspan=101>x1</td></tr>",
        "<tr><td>x1</td></tr>" * 5001,
        "<tr><td colspan=100 rowspan=0>x1</td></tr>" + "<tr></tr>" * 600,
        "<tr><td>" + "x1 " * 4000 + "</td></tr>",
        "<tr><td colspan=100 rowspan=0>" + "x1 " * 3000 + "</td></tr>" + "<tr></tr>" * 50,
    ],
)
def test_tables_outside_the_contract_become_text(rows: str) -> None:
    result = page(f"<table>{rows}</table>")
    assert result.downgraded == 1
    (element,) = result.elements
    assert element.kind is K.OTHER and element.data is None
    assert element.text.count("x1") == rows.count("x1")


# ---------------------------------------------------------------- limits, bad output ---


@pytest.mark.parametrize(
    ("raw", "code"),
    [
        (ProviderPage("<p>cut", complete=False), "output_truncated"),
        (ProviderPage("x" * 200_001), "output_too_large"),
        (ProviderPage("<p>" + "\u0958" * 150_000), "output_too_large"),  # doubles under NFC
        (ProviderPage("<p>a" * 5001), "too_many_elements"),
        (ProviderPage("a\n\n" * 5001, OutputFormat.TEXT), "too_many_elements"),
    ],
)
def test_unusable_output_fails(raw: ProviderPage, code: str) -> None:
    with pytest.raises(ParsingError) as error:
        normalise_page(raw)
    assert error.value.code == code


def test_plain_text_and_code_fences() -> None:
    text = ProviderPage("One\nline\r\n\r\n<b>two</b>\n \n", OutputFormat.TEXT)
    assert [e.text for e in normalise_page(text).elements] == ["One\nline", "<b>two</b>"]
    assert flat("```html\n<h2>T</h2>\n```\n") == [("heading", "T")]
    assert page("  \n").elements == []


def test_unsafe_characters() -> None:
    joiner = "क्\u200dष"
    assert flat(f"<p>a\x00b&#0;\u202e\ud800{joiner}&#x202e;</p>") == [
        ("paragraph", f"ab\ufffd{joiner}")
    ]


@pytest.mark.parametrize(
    "hostile",
    [
        "<" * 200_000,
        "<div>" * 40_000,
        "<table>" * 28_000,
        "<a " * 60_000,
        "<!--" * 50_000,
        "</p" * 60_000,
        "&#" * 100_000,
        "<ol>" * 50_000,
        "<svg>" * 40_000,
        "<p " + "a=" * 90_000 + ">",
        "<table>" + "<tr><td colspan=100 rowspan=5000>" * 6_000,
    ],
)
def test_hostile_markup_is_fast(hostile: str) -> None:
    start = time.monotonic()
    with contextlib.suppress(ParsingError):
        page(hostile)
    assert time.monotonic() - start < 5


def _check_storable(elements: list[ElementData]) -> None:
    """The database's own rules (migration 0005) plus the extraction contract."""
    for e in elements:
        assert (e.kind is K.HEADING) == (e.heading_level is not None)
        assert len(e.text) <= 200_000 and "\0" not in e.text
        assert e.text or e.data
        assert (e.text + json.dumps(e.data, ensure_ascii=False)).encode()
        validate_element_data(e.kind.value, e.data)


def test_random_documents_lose_no_words() -> None:
    rng = random.Random(7)  # noqa: S311
    tags = [
        *normalise._HEADINGS, *(normalise._BLOCKS - {"hr"}), *normalise._TABLE_PARTS,
        *normalise._LISTS, "table", "table", "b", "span", "sup", "zzz",
    ]  # fmt: skip
    for _ in range(1500):
        words, out, stack = [], [], []
        for n in range(rng.randrange(1, 60)):
            roll = rng.random()
            if roll < 0.45:
                word = rng.choice(["w", "शब्द", "&<"]) + f"{n}q"
                words.append(word)
                out.append(html.escape(word) + " ")
            elif roll < 0.8:
                tag = rng.choice(tags)
                stack.append(tag)
                span = rng.choice(["", " colspan=2", " rowspan=3", " rowspan=0"])
                out.append(f"<{tag}{span}>")
            elif stack:
                # Mostly well nested, sometimes not.
                out.append(f"</{stack.pop(rng.choice([-1, -1, -1, 0]))}>")
        elements = list(page("".join(out)).elements)
        _check_storable(elements)
        seen = " ".join(e.text + json.dumps(e.data, ensure_ascii=False) for e in elements)
        assert [w for w in words if w not in seen] == [], "".join(out)


async def test_fixture_provider() -> None:
    parser = FixtureParser({2: ParsingError("provider_busy", retryable=True)})
    png = b"\x89PNG"
    first = normalise_page(await parser.parse_page(png, 1))
    assert [e.kind for e in first.elements] == [K.HEADING, K.PARAGRAPH, K.PARAGRAPH, K.TABLE]
    _check_storable(list(first.elements))
    with pytest.raises(ParsingError):
        await parser.parse_page(png, 2)
    with pytest.raises(ParsingError):
        await parser.parse_page(b"%PDF", 1)
