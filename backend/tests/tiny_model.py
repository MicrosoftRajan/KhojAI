"""A real but tiny ONNX model and tokenizer, written by hand so that tests need no download.
Each token looks up one row of a table: what the embedder adds (prefix, mask, mean, norm) can
then be checked by hand."""

from __future__ import annotations

import hashlib
import json
import struct
import sys
from pathlib import Path

WORDS = ["<s>", "<pad>", "</s>", "<unk>", "query", "passage", ":", "leave", "days", "छुट्टी"]
DIMENSION = 4
MAX_TOKENS = 12


def row(token: int, dimension: int = DIMENSION) -> list[float]:
    first = [float(token + 1), float(token % 3), 1.0, float(-token)]
    return first + [0.0] * (dimension - DIMENSION)


def _varint(n: int) -> bytes:
    out = bytearray()
    while n > 127:
        out.append(n & 127 | 128)
        n >>= 7
    return bytes([*out, n])


def _int(field: int, value: int) -> bytes:
    return _varint(field << 3) + _varint(value)


def _msg(field: int, value: bytes | str) -> bytes:
    raw = value.encode() if isinstance(value, str) else value
    return _varint(field << 3 | 2) + _varint(len(raw)) + raw


def _tensor_info(name: str, kind: int, dims: list[str | int]) -> bytes:
    shape = b"".join(_msg(1, _int(1, d) if isinstance(d, int) else _msg(2, d)) for d in dims)
    return _msg(1, name) + _msg(2, _msg(1, _int(1, kind) + _msg(2, shape)))


def onnx_bytes(dimension: int = DIMENSION) -> bytes:
    table = b"".join(struct.pack(f"<{dimension}f", *row(i, dimension)) for i in range(len(WORDS)))
    weights = _int(1, len(WORDS)) + _int(1, dimension) + _int(2, 1) + _msg(8, "table")
    node = _msg(1, "table") + _msg(1, "input_ids") + _msg(2, "last_hidden_state")
    batch: list[str | int] = ["batch", "tokens"]
    graph = (
        _msg(1, node + _msg(4, "Gather"))
        + _msg(2, "tiny")
        + _msg(5, weights + _msg(9, table))
        + _msg(11, _tensor_info("input_ids", 7, batch))
        + _msg(11, _tensor_info("attention_mask", 7, batch))
        + _msg(12, _tensor_info("last_hidden_state", 1, [*batch, dimension]))
    )
    return _int(1, 8) + _msg(8, _int(2, 17)) + _msg(7, graph)


def tokenizer_json() -> str:
    special = [
        {"id": i, "content": w, "single_word": False, "lstrip": False, "rstrip": False,
         "normalized": False, "special": True}
        for i, w in enumerate(WORDS[:4])
    ]  # fmt: skip
    marks = {w: {"id": w, "ids": [WORDS.index(w)], "tokens": [w]} for w in ("<s>", "</s>")}
    return json.dumps(
        {
            "version": "1.0",
            "truncation": {
                "direction": "Right", "max_length": 5, "strategy": "LongestFirst", "stride": 0
            },
            "padding": None,
            "added_tokens": special,
            "normalizer": None,
            "pre_tokenizer": {"type": "Whitespace"},
            "post_processor": {
                "type": "TemplateProcessing",
                "single": [
                    {"SpecialToken": {"id": "<s>", "type_id": 0}},
                    {"Sequence": {"id": "A", "type_id": 0}},
                    {"SpecialToken": {"id": "</s>", "type_id": 0}},
                ],
                "pair": [
                    {"Sequence": {"id": "A", "type_id": 0}},
                    {"Sequence": {"id": "B", "type_id": 1}},
                ],
                "special_tokens": marks,
            },
            "decoder": None,
            "model": {
                "type": "WordLevel",
                "vocab": {w: i for i, w in enumerate(WORDS)},
                "unk_token": "<unk>",
            },
        }
    )  # fmt: skip


def write(folder: Path, dimension: int = DIMENSION) -> dict[str, tuple[str, int]]:
    """Writes model.onnx and tokenizer.json; returns {name: (sha256, size)}."""
    folder.mkdir(parents=True, exist_ok=True)
    out = {}
    for name, data in (
        ("model.onnx", onnx_bytes(dimension)),
        ("tokenizer.json", tokenizer_json().encode()),
    ):
        (folder / name).write_bytes(data)
        out[name] = (hashlib.sha256(data).hexdigest(), len(data))
    return out


if __name__ == "__main__":
    write(Path(sys.argv[1]), int(sys.argv[2]))
