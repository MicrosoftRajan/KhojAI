"""Local filesystem backend (development and single-host deployments).

Defences:
- Root must be a real directory (not a symlink), owned by this process's uid, mode 0700;
  it lives on a dedicated volume outside any served directory.
- Directories 0700, files 0600 (umask-independent: modes are set explicitly).
- Every path component is opened relative to a directory fd with O_NOFOLLOW, so a symlink
  planted anywhere under the root (workspace directory or file) fails closed instead of
  redirecting reads, writes or deletes outside the root.
- Promotion uses link(2) + unlink(2), which refuses to overwrite an existing object.
- Not encrypted at rest (documented residual risk; use disk/volume encryption, or the
  future encrypted object-storage backend, in production).
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import os
import re
import secrets
import stat
import time
from collections.abc import Iterator
from pathlib import Path

from app.services.storage.base import StagingFile, StorageError, validate_storage_key

_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_STAGING = ".staging"
_STAGING_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{24}\.part$")
_WORKSPACE_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def _check_private_dir(fd: int, what: str) -> None:
    st = os.fstat(fd)
    if not stat.S_ISDIR(st.st_mode):
        raise StorageError(f"{what} is not a directory")
    if st.st_uid != os.geteuid():
        raise StorageError(f"{what} is not owned by the service user")
    if stat.S_IMODE(st.st_mode) & 0o077:
        os.fchmod(fd, 0o700)


def _open_dir(name: str, *, dir_fd: int | None, create: bool, what: str) -> int:
    if create:
        with contextlib.suppress(FileExistsError):
            os.mkdir(name, 0o700, dir_fd=dir_fd)
    try:
        fd = os.open(name, _DIR_FLAGS, dir_fd=dir_fd)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise StorageError(f"{what} is a symlink or not a directory") from exc
        raise StorageError(f"cannot open {what}") from exc
    try:
        _check_private_dir(fd, what)
    except BaseException:
        os.close(fd)
        raise
    return fd


def open_stored(root: Path, key: str) -> int:
    """Read-only descriptor of one stored object. Works on a read-only mount and creates
    nothing, unlike ``LocalStorageBackend``."""
    workspace, name = validate_storage_key(key)
    root_fd = _open_dir(str(root), dir_fd=None, create=False, what="storage root")
    try:
        ws_fd = _open_dir(workspace, dir_fd=root_fd, create=False, what="workspace directory")
    finally:
        os.close(root_fd)
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, dir_fd=ws_fd)
    except OSError as exc:
        raise StorageError("cannot open the stored object") from exc
    finally:
        os.close(ws_fd)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise StorageError("stored object is not a regular file")
    return fd


class _LocalStagingFile:
    def __init__(self, backend: LocalStorageBackend) -> None:
        self._backend = backend
        self.name = f"{secrets.token_urlsafe(18)}.part"
        self._hash = hashlib.sha256()
        self._size = 0
        self._closed = False
        self._removed = False
        self._staging_fd = backend._open_staging_dir()
        try:
            self._fd = os.open(
                self.name,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                0o600,
                dir_fd=self._staging_fd,
            )
        except BaseException:
            os.close(self._staging_fd)
            raise

    @property
    def size(self) -> int:
        return self._size

    @property
    def local_path(self) -> Path:
        return self._backend.root / _STAGING / self.name

    def write(self, data: bytes) -> None:
        view = memoryview(data)
        while view:
            written = os.write(self._fd, view)
            view = view[written:]
        self._hash.update(data)
        self._size += len(data)

    def sha256(self) -> bytes:
        return self._hash.digest()

    def finish(self) -> None:
        if not self._closed:
            os.fsync(self._fd)
            os.close(self._fd)
            self._closed = True

    def abort(self) -> None:
        if not self._closed:
            os.close(self._fd)
            self._closed = True
        if not self._removed:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(self.name, dir_fd=self._staging_fd)
            self._removed = True
        if self._staging_fd >= 0:
            os.close(self._staging_fd)
            self._staging_fd = -1


class LocalStorageBackend:
    def __init__(self, root: Path) -> None:
        if not root.is_absolute():
            raise StorageError("storage root must be an absolute path")
        self.root = root
        root.parent.mkdir(parents=True, exist_ok=True)
        fd = _open_dir(str(root), dir_fd=None, create=True, what="storage root")
        try:
            os.close(_open_dir(_STAGING, dir_fd=fd, create=True, what="staging directory"))
        finally:
            os.close(fd)

    # ---- helpers ----------------------------------------------------------------------
    def _open_root(self) -> int:
        return _open_dir(str(self.root), dir_fd=None, create=False, what="storage root")

    def _open_staging_dir(self) -> int:
        root_fd = self._open_root()
        try:
            return _open_dir(_STAGING, dir_fd=root_fd, create=True, what="staging directory")
        finally:
            os.close(root_fd)

    def _open_workspace_dir(self, workspace: str, *, create: bool) -> int:
        root_fd = self._open_root()
        try:
            return _open_dir(workspace, dir_fd=root_fd, create=create, what="workspace directory")
        finally:
            os.close(root_fd)

    # ---- protocol ---------------------------------------------------------------------
    def open_staging(self) -> StagingFile:
        return _LocalStagingFile(self)

    def promote(self, staging: StagingFile, key: str) -> None:
        if not isinstance(staging, _LocalStagingFile):
            raise StorageError("foreign staging file")
        workspace, name = validate_storage_key(key)
        staging.finish()
        ws_fd = self._open_workspace_dir(workspace, create=True)
        try:
            # linkat(2) never overwrites and does not follow a symlinked source.
            os.link(
                staging.name,
                name,
                src_dir_fd=staging._staging_fd,
                dst_dir_fd=ws_fd,
                follow_symlinks=False,
            )
            os.fsync(ws_fd)
        except FileExistsError as exc:
            raise StorageError("storage key collision") from exc
        except OSError as exc:
            raise StorageError("promote failed") from exc
        finally:
            os.close(ws_fd)
        staging.abort()  # removes the staging name; the promoted link remains

    def delete(self, key: str) -> bool:
        workspace, name = validate_storage_key(key)
        try:
            ws_fd = self._open_workspace_dir(workspace, create=False)
        except StorageError:
            if not os.path.lexists(self.root / workspace):
                return False
            raise
        try:
            st = os.stat(name, dir_fd=ws_fd, follow_symlinks=False)
            if not stat.S_ISREG(st.st_mode):
                raise StorageError("refusing to delete a non-regular file")
            os.unlink(name, dir_fd=ws_fd)  # unlink never follows symlinks
            os.fsync(ws_fd)
            return True
        except FileNotFoundError:
            return False
        except StorageError:
            raise
        except OSError as exc:
            raise StorageError("delete failed") from exc
        finally:
            os.close(ws_fd)

    def exists(self, key: str) -> bool:
        workspace, name = validate_storage_key(key)
        try:
            ws_fd = self._open_workspace_dir(workspace, create=False)
        except StorageError:
            return False
        try:
            st = os.stat(name, dir_fd=ws_fd, follow_symlinks=False)
            return stat.S_ISREG(st.st_mode)
        except FileNotFoundError:
            return False
        finally:
            os.close(ws_fd)

    def iter_keys(self) -> Iterator[tuple[str, float]]:
        root_fd = self._open_root()
        try:
            with os.scandir(root_fd) as entries:
                workspaces = [
                    e.name
                    for e in entries
                    if _WORKSPACE_RE.fullmatch(e.name) and e.is_dir(follow_symlinks=False)
                ]
        finally:
            os.close(root_fd)
        for workspace in workspaces:
            ws_fd = self._open_workspace_dir(workspace, create=False)
            try:
                with os.scandir(ws_fd) as files:
                    for f in files:
                        key = f"{workspace}/{f.name}"
                        try:
                            validate_storage_key(key)
                        except StorageError:
                            continue
                        if f.is_file(follow_symlinks=False):
                            yield key, f.stat(follow_symlinks=False).st_mtime
            finally:
                os.close(ws_fd)

    def iter_stale_staging(self, older_than_s: float) -> Iterator[str]:
        cutoff = time.time() - older_than_s
        fd = self._open_staging_dir()
        try:
            with os.scandir(fd) as entries:
                stale = [
                    e.name
                    for e in entries
                    if _STAGING_NAME_RE.fullmatch(e.name)
                    and e.stat(follow_symlinks=False).st_mtime < cutoff
                ]
        finally:
            os.close(fd)
        yield from stale

    def remove_staging(self, name: str) -> None:
        if not _STAGING_NAME_RE.fullmatch(name):
            raise StorageError("invalid staging name")
        fd = self._open_staging_dir()
        try:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(name, dir_fd=fd)
        finally:
            os.close(fd)
