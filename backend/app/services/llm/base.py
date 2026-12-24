"""Provider interface. A draft is untrusted: ``services/rag/verify.py`` decides what is shown."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict


class LLMError(Exception):
    """``code`` is safe to store and log; the provider's own message is not kept. Tokens are None
    when it is unknown what the failed call used."""

    def __init__(
        self, code: str, input_tokens: int | None = None, output_tokens: int | None = None
    ) -> None:
        super().__init__(code)
        self.code = code
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens


class _Output(BaseModel):
    # hide_input: a validation error must not quote document text.
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


class Support(_Output):
    evidence_id: str
    quote: str


class Claim(_Output):
    text: str
    support: list[Support]


class Draft(_Output):
    status: Literal["answered", "not_found", "conflict"]
    claims: list[Claim]


@dataclass(frozen=True)
class LLMSpec:
    provider: str
    model_id: str


@dataclass(frozen=True)
class LLMRequest:
    system: str  # fixed text from code
    content: str = field(repr=False)  # JSON with untrusted evidence and the question


@dataclass(frozen=True)
class LLMResult:
    draft: Draft
    input_tokens: int
    output_tokens: int


class LLMProvider(Protocol):
    @property
    def spec(self) -> LLMSpec: ...

    async def generate(self, request: LLMRequest) -> LLMResult:
        """Raises ``LLMError``, also for an answer that is refused, cut off or malformed."""

    async def check(self) -> None:
        """Raises unless the credential works and the model exists. Generates nothing."""

    async def close(self) -> None: ...
