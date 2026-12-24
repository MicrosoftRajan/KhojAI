"""An answer without a model: DEVELOPMENT AND TESTS ONLY (settings refuse it in staging and
production). It repeats the first sentence of the first passage, whatever the question."""

from __future__ import annotations

import json

from app.services.chunking.normalise import clean_line, sentences
from app.services.llm.base import Claim, Draft, LLMRequest, LLMResult, LLMSpec, Support


class FakeLLMProvider:
    spec = LLMSpec("fake", "patramiq/first-sentence")

    async def generate(self, request: LLMRequest) -> LLMResult:
        evidence = json.loads(request.content)["evidence"][0]
        quote = next(
            (s.strip()[:500] for s in sentences(evidence["text"]) if len(clean_line(s)) >= 8), ""
        )
        claim = Claim(text=quote, support=[Support(evidence_id=evidence["id"], quote=quote)])
        return LLMResult(Draft(status="answered", claims=[claim]), 0, 0)

    async def check(self) -> None: ...

    async def close(self) -> None: ...
