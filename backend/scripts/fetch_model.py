"""Download pinned model files and verify them. Run by hand; the application never downloads.

    uv run python scripts/fetch_model.py                      # tokenizer for chunking, 17 MB
    uv run python scripts/fetch_model.py --model me5-small    # and an embedding model, 490 MB

Only files pinned by revision, size and SHA-256 in code can be fetched. A file that does not
match is deleted and nothing is replaced.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import sys
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.services.chunking.tokens import CHUNK_TOKENIZER, PinnedFile  # noqa: E402
from app.services.embeddings.catalog import CATALOG  # noqa: E402

DEFAULT_DIR = ROOT / ".cache" / "models"  # git-ignored
HOST = "https://huggingface.co"


def target_path(file: PinnedFile, directory: Path = DEFAULT_DIR) -> Path:
    return directory / file.model_id.replace("/", "--") / file.revision / file.name


def _matches(path: Path, file: PinnedFile) -> bool:
    if not path.is_file() or path.stat().st_size != file.size:
        return False
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest() == file.sha256


def fetch(file: PinnedFile, directory: Path = DEFAULT_DIR, host: str = HOST) -> Path:
    target = target_path(file, directory)
    if _matches(target, file):
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    url = f"{host}/{file.model_id}/resolve/{file.revision}/{file.name}"
    handle, name = tempfile.mkstemp(dir=target.parent, prefix=".partial-")
    partial = Path(name)
    try:
        with (
            os.fdopen(handle, "wb") as out,
            urllib.request.urlopen(url, timeout=60) as response,  # noqa: S310  # nosec B310 - https constant
        ):
            remaining = file.size + 1  # one more than allowed, to notice a longer file
            while remaining and (block := response.read(min(1 << 20, remaining))):
                out.write(block)
                remaining -= len(block)
        if not _matches(partial, file):
            raise ValueError("downloaded file does not match its pinned size and hash")
        partial.chmod(0o444)
        partial.replace(target)
    finally:
        partial.unlink(missing_ok=True)
    return target


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("--dir", type=Path, default=DEFAULT_DIR)
    parser.add_argument("--model", choices=sorted(CATALOG))
    args = parser.parse_args()
    files = [CHUNK_TOKENIZER]
    if args.model:
        entry = CATALOG[args.model]
        files += [
            PinnedFile(entry.spec.model_id, entry.spec.model_revision, f.name, f.sha256, f.size)
            for f in (entry.tokenizer, entry.weights)
        ]
    try:
        for file in files:
            print(f"verified: {fetch(file, args.dir)}")
    except (OSError, ValueError) as exc:
        print(f"failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
