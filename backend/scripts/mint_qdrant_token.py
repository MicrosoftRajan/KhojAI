#!/usr/bin/env python3
"""Mints a Qdrant access token (JWT, HS256) limited to named collections.

  python3 scripts/mint_qdrant_token.py --secret-file S --out F --access r --collection NAME

``r`` = read points; ``rw`` = also write points and payload indexes. Neither can create or
drop collections. Global access cannot be requested here on purpose: that is what the admin
key is for. A token limits collections, not workspaces.

``--keep-valid`` leaves an existing token alone if it is signed with the current secret, grants
exactly the requested access and is valid for at least 7 more days. The secret and the token
are only read from and written to files, never printed. Standard library only, so it runs
before dependencies are installed.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

MIN_SECRET_BYTES = 32
RENEW_BEFORE_S = 7 * 86400
MAX_DAYS = 365
_COLLECTION = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,127}$")


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _unb64(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _sign(secret: bytes, signing_input: str) -> bytes:
    return hmac.new(secret, signing_input.encode(), hashlib.sha256).digest()


def access_claim(collections: list[str], access: str) -> list[dict[str, str]]:
    if access not in ("r", "rw"):
        raise ValueError("access must be r or rw")
    if not collections:
        raise ValueError("at least one collection is required")
    for name in collections:
        if not _COLLECTION.fullmatch(name):
            raise ValueError("invalid collection name")
    return [{"collection": c, "access": access} for c in sorted(set(collections))]


def mint(secret: bytes, access: list[dict[str, str]], expires_at: int) -> str:
    if len(secret) < MIN_SECRET_BYTES:
        raise ValueError(f"the signing secret must be at least {MIN_SECRET_BYTES} bytes")
    header = _b64(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
    claims = {"access": access, "exp": expires_at}
    body = _b64(json.dumps(claims, separators=(",", ":")).encode())
    return f"{header}.{body}.{_b64(_sign(secret, f'{header}.{body}'))}"


def still_good(token: str, secret: bytes, access: list[dict[str, str]], now: float) -> bool:
    try:
        header, body, signature = token.strip().split(".")
        if not hmac.compare_digest(_unb64(signature), _sign(secret, f"{header}.{body}")):
            return False
        claims: dict[str, Any] = json.loads(_unb64(body))
        return bool(claims["access"] == access and claims["exp"] - now > RENEW_BEFORE_S)
    except (ValueError, KeyError, TypeError):
        return False


def write_private(path: Path, value: str) -> None:
    """Atomic replace; mkstemp creates the file with mode 0600."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".token-")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(value)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Mint a collection-scoped Qdrant token.")
    p.add_argument("--secret-file", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--access", choices=("r", "rw"), required=True)
    p.add_argument("--collection", action="append", required=True)
    p.add_argument("--days", type=int, default=90)
    p.add_argument("--keep-valid", action="store_true")
    a = p.parse_args(argv)
    if not 1 <= a.days <= MAX_DAYS:
        p.error(f"--days must be between 1 and {MAX_DAYS}")
    try:
        secret = a.secret_file.read_bytes().strip()
        access = access_claim(a.collection, a.access)
        now = time.time()
        if a.keep_valid and a.out.is_file() and still_good(a.out.read_text(), secret, access, now):
            return 0
        write_private(a.out, mint(secret, access, int(now) + a.days * 86400))
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"created token: {a.out.name} ({a.access}, {a.days} days)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
