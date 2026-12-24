"""One small PAID question to the configured model, with made-up text. Run by hand, never in CI.

    docker compose -f infrastructure/docker-compose.yml exec api python scripts/check_llm.py

Shows that the key, the model and the answer checks work together. It says nothing about quality.
"""

from __future__ import annotations

import asyncio
import hashlib
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import get_settings
from app.db.repositories.search import Passage
from app.services.llm.base import LLMError
from app.services.llm.factory import build_llm
from app.services.rag.context import Evidence
from app.services.rag.prompt import build_request
from app.services.rag.query import Language
from app.services.rag.verify import verify

TEXTS = (
    "छुट्टी नियम\n\nकर्मचारी को साल में १२ दिन का आकस्मिक अवकाश मिलता है।",
    "Travel\n\nGrade: B; Daily allowance: ₹1,500\nGrade: C; Daily allowance: ₹1,200",
)
QUESTIONS = (
    ("Casual leave kitne din ki milti hai?", Language.HINGLISH, True),
    ("What is the daily allowance for grade C?", Language.ENGLISH, True),
    ("What is the office wifi password?", Language.ENGLISH, False),
)


def _evidence(n: int, content: str) -> Evidence:
    chunk, workspace, document, job = (uuid.uuid4() for _ in range(4))
    digest = hashlib.sha256(content.encode()).digest()
    passage = Passage(chunk, workspace, document, job, n, 1, 1, "text", [], content, 50, digest)
    return Evidence(f"E{n}", "D1", passage)


async def main() -> int:
    llm = build_llm(get_settings())
    if llm is None:
        print(
            "no key: put it in infrastructure/secrets/patramiq_anthropic_api_key, restart the api"
        )
        return 1
    evidence = [_evidence(n, t) for n, t in enumerate(TEXTS, 1)]
    good = True
    try:
        await llm.check()
        for question, language, answerable in QUESTIONS:
            result = await llm.generate(build_request(evidence, question, language))
            checked = verify(result.draft, evidence)
            ok = bool(checked.claims) is answerable
            good &= ok
            print(
                f"{'ok' if ok else 'UNEXPECTED'}: {question}\n"
                f"  {[c.text for c in checked.claims] or result.draft.status}"
                f" removed={checked.rejected}"
                f" tokens={result.input_tokens}+{result.output_tokens}"
            )
    except LLMError as exc:
        print(f"failed: {exc.code}")
        return 1
    finally:
        await llm.close()
    return 0 if good else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
