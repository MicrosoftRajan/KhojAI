"""Only one module may read or write vectors, because it alone adds the tenant filter."""

from __future__ import annotations

import re
from pathlib import Path

APP = Path(__file__).resolve().parents[2] / "app"
CHUNK_INDEX = "services/vectorstore/chunk_index.py"
# These hold a client to create, pass on, ping or close it.
HOLDERS = {
    "dependencies.py",
    "services/vectorstore/qdrant_provider.py",
    "services/indexing/operations.py",
}


def test_only_the_chunk_index_uses_the_qdrant_point_api() -> None:
    importers = {
        p.relative_to(APP).as_posix(): p.read_text()
        for p in APP.rglob("*.py")
        if re.search(r"^\s*(from|import) qdrant_client", p.read_text(), re.M)
    }
    assert set(importers) == HOLDERS | {CHUNK_INDEX}
    calls = {
        method
        for name in HOLDERS
        for method in re.findall(r"\b(?:client|admin|qdrant)\.(\w+)\(", importers[name])
    }
    assert calls <= {"get_collections"}
