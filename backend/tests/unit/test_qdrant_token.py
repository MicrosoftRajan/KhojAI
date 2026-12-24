"""scripts/mint_qdrant_token.py: least-privilege tokens only, never printed."""

from __future__ import annotations

import importlib.util
import json
import stat
import sys
import time
from pathlib import Path

import jwt
import pytest

_PATH = Path(__file__).resolve().parents[2] / "scripts" / "mint_qdrant_token.py"
_spec = importlib.util.spec_from_file_location("mint_qdrant_token", _PATH)
assert _spec and _spec.loader
minter = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = minter
_spec.loader.exec_module(minter)

SECRET = "s" * 40


@pytest.fixture
def files(tmp_path: Path) -> tuple[Path, Path]:
    secret = tmp_path / "secret"
    secret.write_text(SECRET)
    return secret, tmp_path / "token"


def _run(files: tuple[Path, Path], *extra: str, access: str = "r", name: str = "chunks_a") -> int:
    secret, out = files
    args = ["--secret-file", str(secret), "--out", str(out), "--access", access]
    return minter.main([*args, "--collection", name, *extra])  # type: ignore[no-any-return]


def test_token_is_standard_scoped_and_expires(
    files: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(files, "--days", "30") == 0
    token = files[1].read_text()
    claims = jwt.decode(token, SECRET, algorithms=["HS256"])  # independent implementation
    assert claims["access"] == [{"collection": "chunks_a", "access": "r"}]
    assert abs(claims["exp"] - time.time() - 30 * 86400) < 60
    assert stat.S_IMODE(files[1].stat().st_mode) == 0o600
    out = capsys.readouterr()
    assert token not in out.out + out.err and SECRET not in out.out + out.err


@pytest.mark.parametrize("args", [["--access", "m"], ["--access", "r", "--days", "0"], []])
def test_global_access_and_bad_lifetimes_cannot_be_requested(
    files: tuple[Path, Path], args: list[str]
) -> None:
    base = ["--secret-file", str(files[0]), "--out", str(files[1]), "--collection", "c"]
    with pytest.raises(SystemExit):
        minter.main([*base, *args])
    assert not files[1].exists()


@pytest.mark.parametrize("name", ["", "*", "../x", "a b", "A"])
def test_odd_collection_names_are_refused(files: tuple[Path, Path], name: str) -> None:
    assert _run(files, name=name) == 1
    assert not files[1].exists()


def test_short_secret_is_refused(files: tuple[Path, Path]) -> None:
    files[0].write_text("short")
    assert _run(files) == 1


def test_keep_valid_renews_only_when_needed(files: tuple[Path, Path]) -> None:
    secret, out = files
    assert _run(files) == 0
    original = out.read_text()
    assert _run(files, "--keep-valid") == 0
    assert out.read_text() == original

    def renewed() -> bool:
        before = out.read_text()
        assert _run(files, "--keep-valid") == 0
        return out.read_text() != before

    access = minter.access_claim(["chunks_a"], "r")
    out.write_text(minter.mint(SECRET.encode(), access, int(time.time()) + 86400))
    assert renewed()  # close to expiry
    out.write_text(minter.mint(SECRET.encode(), minter.access_claim(["chunks_a"], "rw"), 2**32))
    assert renewed()  # different access than requested
    out.write_text("garbage")
    assert renewed()
    secret.write_text("t" * 40)
    assert renewed()  # signing secret was rotated
    assert json.dumps(access)
