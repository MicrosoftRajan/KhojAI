"""Local storage backend: key scheme, permissions, atomicity and symlink defences."""

from __future__ import annotations

import hashlib
import os
import stat
import uuid
from pathlib import Path

import pytest

from app.services.storage import StorageError, new_storage_key, validate_storage_key
from app.services.storage.local import LocalStorageBackend

WS = uuid.UUID("0b9f3c8e-2c7a-4f4e-9d1a-5b6c7d8e9f01")


@pytest.fixture
def backend(tmp_path: Path) -> LocalStorageBackend:
    return LocalStorageBackend(tmp_path / "store")


def _mode(path: Path) -> int:
    return stat.S_IMODE(os.lstat(path).st_mode)


def _put(backend: LocalStorageBackend, data: bytes = b"%PDF-1.7 test") -> str:
    staging = backend.open_staging()
    staging.write(data)
    key = new_storage_key(WS)
    backend.promote(staging, key)
    return key


# ---------------------------------------------------------------- keys ---------------


def test_generated_keys_are_valid_unique_and_scoped() -> None:
    keys = {new_storage_key(WS) for _ in range(200)}
    assert len(keys) == 200
    for key in keys:
        workspace, name = validate_storage_key(key)
        assert workspace == str(WS) and name.endswith(".pdf") and len(name) == 36


@pytest.mark.parametrize(
    "key",
    [
        "../etc/passwd",
        f"{WS}/../../etc/passwd.pdf",
        f"/{WS}/{'a' * 32}.pdf",
        f"{WS}/{'a' * 31}.pdf",
        f"{WS}/{'a' * 32}.PDF",
        f"{WS}/{'a' * 32}.pdf/",
        f"{WS}/{'a' * 30}/..pdf",
        f"{str(WS).upper()}/{'a' * 32}.pdf",
        f"{WS}/{'a' * 32}.pdf\x00",
        f"{WS}\\{'a' * 32}.pdf",
        "",
    ],
)
def test_malicious_keys_rejected(key: str) -> None:
    with pytest.raises(StorageError):
        validate_storage_key(key)


# ---------------------------------------------------------------- basic flow ---------


def test_staging_hashes_counts_and_promotes(backend: LocalStorageBackend) -> None:
    data = b"%PDF-1.7\n" + os.urandom(200_000)
    staging = backend.open_staging()
    for i in range(0, len(data), 65536):
        staging.write(data[i : i + 65536])
    assert staging.size == len(data)
    assert staging.sha256() == hashlib.sha256(data).digest()
    assert _mode(staging.local_path) == 0o600
    key = new_storage_key(WS)
    backend.promote(staging, key)
    final = backend.root / key
    assert final.read_bytes() == data
    assert _mode(final) == 0o600
    assert _mode(final.parent) == 0o700 and _mode(backend.root) == 0o700
    assert not staging.local_path.exists()  # staging name removed after promotion
    assert backend.exists(key)
    assert dict(backend.iter_keys()).keys() == {key}


def test_abort_removes_partial_file_and_is_idempotent(backend: LocalStorageBackend) -> None:
    staging = backend.open_staging()
    staging.write(b"%PDF-partial")
    path = staging.local_path
    assert path.exists()
    staging.abort()
    staging.abort()
    assert not path.exists()


def test_promote_never_overwrites(backend: LocalStorageBackend) -> None:
    key = _put(backend, b"%PDF-original")
    staging = backend.open_staging()
    staging.write(b"%PDF-attacker")
    with pytest.raises(StorageError):
        backend.promote(staging, key)
    staging.abort()
    assert (backend.root / key).read_bytes() == b"%PDF-original"


def test_delete_is_idempotent(backend: LocalStorageBackend) -> None:
    key = _put(backend)
    assert backend.delete(key) is True
    assert backend.delete(key) is False
    assert backend.delete(new_storage_key(uuid.uuid4())) is False
    assert not backend.exists(key)


# ---------------------------------------------------------------- root checks --------


def test_relative_root_refused(tmp_path: Path) -> None:
    with pytest.raises(StorageError):
        LocalStorageBackend(Path("relative/store"))


def test_symlinked_root_refused(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir(mode=0o700)
    link = tmp_path / "link"
    link.symlink_to(real)
    with pytest.raises(StorageError, match="symlink"):
        LocalStorageBackend(link)


def test_root_that_is_a_file_refused(tmp_path: Path) -> None:
    f = tmp_path / "file"
    f.write_bytes(b"x")
    with pytest.raises(StorageError):
        LocalStorageBackend(f)


def test_loose_root_permissions_are_tightened(tmp_path: Path) -> None:
    root = tmp_path / "loose"
    root.mkdir(mode=0o755)
    os.chmod(root, 0o777)  # noqa: S103 - deliberately loose to prove it gets tightened
    LocalStorageBackend(root)
    assert _mode(root) == 0o700


# ---------------------------------------------------------------- symlink attacks ----


def test_symlinked_workspace_dir_cannot_redirect_writes(
    backend: LocalStorageBackend, tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (backend.root / str(WS)).symlink_to(outside, target_is_directory=True)
    staging = backend.open_staging()
    staging.write(b"%PDF-1.7")
    with pytest.raises(StorageError, match="symlink"):
        backend.promote(staging, new_storage_key(WS))
    staging.abort()
    assert list(outside.iterdir()) == []


def test_symlinked_workspace_dir_cannot_redirect_deletes(
    backend: LocalStorageBackend, tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    victim_name = f"{'v' * 32}.pdf"
    victim = outside / victim_name
    victim.write_bytes(b"precious")
    (backend.root / str(WS)).symlink_to(outside, target_is_directory=True)
    with pytest.raises(StorageError):
        backend.delete(f"{WS}/{victim_name}")
    assert victim.read_bytes() == b"precious"
    assert backend.exists(f"{WS}/{victim_name}") is False


def test_symlinked_file_is_never_followed_or_deleted_through(
    backend: LocalStorageBackend, tmp_path: Path
) -> None:
    victim = tmp_path / "victim.txt"
    victim.write_bytes(b"precious")
    key = _put(backend)
    (backend.root / key).unlink()
    (backend.root / key).symlink_to(victim)
    assert backend.exists(key) is False
    with pytest.raises(StorageError, match="non-regular"):
        backend.delete(key)
    assert victim.read_bytes() == b"precious"
    assert key not in dict(backend.iter_keys())


def test_symlinked_staging_dir_refused(backend: LocalStorageBackend, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    staging_dir = backend.root / ".staging"
    staging_dir.rmdir()
    staging_dir.symlink_to(outside, target_is_directory=True)
    with pytest.raises(StorageError, match="symlink"):
        backend.open_staging()
    assert list(outside.iterdir()) == []


def test_stale_staging_listed_and_removed(backend: LocalStorageBackend) -> None:
    staging = backend.open_staging()
    staging.write(b"%PDF-abandoned")
    staging.finish()
    name = staging.local_path.name
    old = staging.local_path.stat().st_mtime - 7200
    os.utime(staging.local_path, (old, old))
    assert list(backend.iter_stale_staging(3600)) == [name]
    backend.remove_staging(name)
    assert not staging.local_path.exists()
    with pytest.raises(StorageError):
        backend.remove_staging("../../etc/passwd")
