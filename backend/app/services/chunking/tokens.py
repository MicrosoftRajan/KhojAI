"""Token counting. Sizes are counted in tokens, not characters, because Devanagari and Latin
text need very different numbers of tokens per character."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

# An unknown script can turn any amount of text into one token. Text is therefore never
# counted as less than one token per this many characters.
MAX_CHARS_PER_TOKEN = 16


@dataclass(frozen=True)
class PinnedFile:
    model_id: str
    revision: str
    name: str
    sha256: str
    size: int


# Part of the chunk profile: another tokenizer needs another profile.
CHUNK_TOKENIZER = PinnedFile(
    model_id="intfloat/multilingual-e5-base",
    revision="d128750597153bb5987e10b1c3493a34e5a4502a",
    name="tokenizer.json",
    sha256="62c24cdc13d4c9952d63718d6c9fa4c287974249e16b7ade6d5a85e7bbb75626",
    size=17_082_660,
)


class TokenCounter(Protocol):
    def count(self, text: str) -> int:
        """Tokens in ``text``, without special tokens."""


class FileTokenCounter:
    """Counts with a local ``tokenizer.json``. Never downloads anything."""

    def __init__(self, path: Path, *, sha256: str = CHUNK_TOKENIZER.sha256) -> None:
        # Imported here: installed only where the indexer runs.
        from tokenizers import Tokenizer

        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != sha256:
            raise ValueError("tokenizer file does not match its pinned hash")
        self._tokenizer = Tokenizer.from_buffer(raw)  # the bytes just checked, not the path
        # The file may ask for truncation, which would hide text that is too long.
        self._tokenizer.no_truncation()
        self._tokenizer.no_padding()

    def count(self, text: str) -> int:
        return len(self._tokenizer.encode(text, add_special_tokens=False).ids)


def cost(counter: TokenCounter, text: str) -> int:
    return max(counter.count(text), -(-len(text) // MAX_CHARS_PER_TOKEN))
