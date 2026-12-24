"""Deterministic stand-in for a real provider: DEVELOPMENT AND TESTS ONLY.

It does not read the image. Settings refuse it in staging and production.
"""

from __future__ import annotations

from collections.abc import Mapping

from app.services.parsing.base import ParserSpec, ParsingError, ProviderPage

_PAGE = """<h1>Synthetic page {n}</h1>
<p>This text comes from the fixture provider, not from the document.</p>
<p>यह कृत्रिम पाठ है। Yeh asli document ka text nahi hai.</p>
<table><caption>Synthetic table {n}</caption>
<thead><tr><th>Grade</th><th>Days</th></tr></thead>
<tbody><tr><td>A</td><td>{n}</td></tr></tbody></table>"""


class FixtureParser:
    def __init__(self, pages: Mapping[int, ProviderPage | ParsingError] | None = None) -> None:
        self._pages = pages or {}

    @property
    def spec(self) -> ParserSpec:
        return ParserSpec(provider="fixture", model_revision=None)

    async def parse_page(self, png: bytes, page_number: int) -> ProviderPage:
        if not png.startswith(b"\x89PNG"):
            raise ParsingError("invalid_image", retryable=False)
        page = self._pages.get(page_number) or ProviderPage(_PAGE.format(n=page_number))
        if isinstance(page, ParsingError):
            raise page
        return page

    async def aclose(self) -> None:
        return None
