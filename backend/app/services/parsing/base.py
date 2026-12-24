"""Interface between the ingestion worker and whatever reads a page image.

Provider output is untrusted: the model can misread, invent, loop, or repeat instructions
printed on the page. It is data for the normaliser and never controls anything.
"""

from __future__ import annotations

import enum
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from app.db.repositories.processing import ElementData

# Stored with every attempt. Change it whenever rendering limits, prompts or normaliser rules
# change what is extracted from the same page.
PIPELINE_VERSION = "page-html-v1"


class OutputFormat(enum.StrEnum):
    HTML = "html"  # preferred: the only format that preserves merged table cells
    TEXT = "text"


@dataclass(frozen=True)
class ParserSpec:
    provider: str
    model_revision: str | None


@dataclass(frozen=True)
class ProviderPage:
    content: str
    format: OutputFormat = OutputFormat.HTML
    complete: bool = True  # False: the output was cut off, e.g. at the token limit
    unreadable: bool = False  # the provider said that it cannot read the page
    input_tokens: int | None = None
    output_tokens: int | None = None


class ParsingError(Exception):
    """``code`` is safe to store and log. ``retryable``: a later identical try may succeed.
    ``unavailable``: the provider itself is down, so other pages would fail as well."""

    def __init__(self, code: str, *, retryable: bool, unavailable: bool = False) -> None:
        super().__init__(code)
        self.code = code
        self.retryable = retryable or unavailable
        self.unavailable = unavailable


@dataclass(frozen=True)
class NormalisedPage:
    elements: Sequence[ElementData]
    downgraded: int = 0  # tables stored as plain text because they do not fit the contract


class PageParser(Protocol):
    @property
    def spec(self) -> ParserSpec: ...

    async def parse_page(self, png: bytes, page_number: int) -> ProviderPage:
        """Raises ``ParsingError``."""
        ...

    async def aclose(self) -> None: ...
