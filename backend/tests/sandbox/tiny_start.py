"""Starts the embedder, the indexer, the API or the operations command with the tiny model in place
of ``me5-small`` (TESTS ONLY, mounted by docker-compose.sandbox.yml and docker-compose.e2e.yml).
Hashes are still checked."""

import functools
import hashlib
import runpy
import sys
from pathlib import Path

FOLDER = Path("/models/test--tiny/r1")
what = sys.argv.pop(1)
sys.path.insert(0, "/opt/embedder" if what == "embedder" else "/srv")

if what == "embedder":
    import catalog
else:
    from app.services.embeddings import catalog  # type: ignore[no-redef]


def pinned(name):  # type: ignore[no-untyped-def]
    data = (FOLDER / name).read_bytes()
    return catalog.ModelFile(name, hashlib.sha256(data).hexdigest(), len(data))


spec = catalog.EmbeddingSpec("onnx", "test/tiny", "r1", 384, 512, "tiny-v1")
tokenizer = pinned("tokenizer.json")
catalog.CATALOG["me5-small"] = catalog.CatalogEntry(
    spec, pinned("model.onnx"), tokenizer, "query: ", "passage: "
)

if what == "embedder":
    import embedder_server

    embedder_server.main()
elif what == "indexer":
    import asyncio

    from app.workers import indexer

    indexer.FileTokenCounter = functools.partial(  # type: ignore[misc,assignment]
        indexer.FileTokenCounter, sha256=tokenizer.sha256
    )
    asyncio.run(indexer.main())
elif what == "uvicorn":  # the API, with the command line of docker-compose.yml
    import uvicorn

    uvicorn.main()
else:
    runpy.run_path("/srv/scripts/manage_index.py", run_name="__main__")
