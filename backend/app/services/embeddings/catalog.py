"""Embedding models that may be used, pinned by revision, size and hash.

Also runs inside the embedder container: standard library only. Everything here decides what a
vector means, so changing an entry requires a new embedding space.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class EmbeddingSpec:
    """Vectors are comparable only if all of these are equal."""

    provider: str
    model_id: str
    model_revision: str
    dimension: int
    max_tokens: int
    encoding_version: str


@dataclass(frozen=True)
class ModelFile:
    name: str
    sha256: str
    size: int


@dataclass(frozen=True)
class CatalogEntry:
    spec: EmbeddingSpec
    weights: ModelFile
    tokenizer: ModelFile
    query_prefix: str
    document_prefix: str


# E5: "query: " / "passage: " prefixes, mean over the attention mask, L2 normalisation.
E5_ENCODING = "e5-mean-l2-v1"


def _e5(
    model: str, revision: str, dimension: int, weights: ModelFile, tokenizer: ModelFile
) -> CatalogEntry:
    spec = EmbeddingSpec("onnx", f"intfloat/{model}", revision, dimension, 512, E5_ENCODING)
    return CatalogEntry(spec, weights, tokenizer, "query: ", "passage: ")


CATALOG = {
    "me5-small": _e5(
        "multilingual-e5-small",
        "614241f622f53c4eeff9890bdc4f31cfecc418b3",
        384,
        ModelFile(
            "onnx/model.onnx",
            "ca456c06b3a9505ddfd9131408916dd79290368331e7d76bb621f1cba6bc8665",
            470_268_510,
        ),
        ModelFile(
            "tokenizer.json",
            "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39",
            17_082_730,
        ),
    ),
    "me5-base": _e5(
        "multilingual-e5-base",
        "d128750597153bb5987e10b1c3493a34e5a4502a",
        768,
        ModelFile(
            "onnx/model.onnx",
            "84a4d426f7e87a6bf5bf195f0bae2c4a7d15f675b23ca96f42fab8326d7a77aa",
            1_110_059_084,
        ),
        ModelFile(
            "tokenizer.json",
            "62c24cdc13d4c9952d63718d6c9fa4c287974249e16b7ade6d5a85e7bbb75626",
            17_082_660,
        ),
    ),
}
