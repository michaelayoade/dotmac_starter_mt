"""A storage provider that keeps objects on one local or mounted directory.

For single-host deployments and tests. The deployment chooses ``root``; the
directory must be private to the application and included in its backups.
"""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import IO

from dotmac_kernel.preview_guard import refuse_outside

from dotmac_files.providers import (
    ObjectInfo,
    ObjectMissing,
    StorageBoundaryViolation,
    StorageConflict,
    StorageUnavailable,
)

# Any visible name, so an application's existing files can be read in place:
# no leading dot, backslash or control character.
_SEGMENT = re.compile(r"[^.\\\x00-\x1f\x7f][^\\\x00-\x1f\x7f]*")
_PARTIAL = ".partial-"
_CHUNK = 65_536


class LocalDiskStorageProvider:
    """``StorageProvider`` over a directory; keys never leave it."""

    def __init__(self, root: str | os.PathLike[str], *, code: str = "local_disk"):
        path = Path(root)
        if not path.is_absolute():
            raise ValueError("storage root must be an absolute path")
        self._root = path.resolve()
        self.code = code

    def _path(self, key: str) -> Path:
        if not all(_SEGMENT.fullmatch(part) for part in key.split("/")):
            raise StorageBoundaryViolation("object key is not a safe relative key")
        path = self._root / key
        if path.resolve() != path:
            raise StorageBoundaryViolation("object key resolves outside its path")
        return path

    def put(
        self,
        key: str,
        content: IO[bytes],
        *,
        content_type: str,
        size_bytes: int,
        checksum_sha256: str,
    ) -> None:
        """Write one immutable object, or prove identical replay."""
        refuse_outside("file storage")
        path = self._path(key)
        try:
            partial = _write_beside(path, content, size_bytes, checksum_sha256)
            try:
                try:
                    # A hard link publishes atomically and never overwrites.
                    os.link(partial, path)
                except FileExistsError:
                    if _digest(path) != checksum_sha256:
                        raise StorageConflict(
                            "an immutable key already holds different bytes"
                        ) from None
            finally:
                partial.unlink(missing_ok=True)
        except OSError as exc:
            raise StorageUnavailable("local storage could not be written") from exc

    def replace_damaged(
        self,
        key: str,
        content: IO[bytes],
        *,
        aside_key: str,
        size_bytes: int,
        checksum_sha256: str,
    ) -> None:
        """Swap the recorded content in for what stands at ``key`` in one move,
        keeping that at ``aside_key``. The key is never without a file."""
        refuse_outside("file storage")
        path, aside = self._path(key), self._path(aside_key)
        try:
            partial = _write_beside(path, content, size_bytes, checksum_sha256)
            try:
                aside.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                os.link(path, aside)
                try:
                    os.replace(partial, path)
                except OSError:
                    aside.unlink(missing_ok=True)
                    raise
            finally:
                partial.unlink(missing_ok=True)
        except OSError as exc:
            raise StorageUnavailable("local storage could not be written") from exc

    def open(self, key: str) -> IO[bytes]:
        path = self._path(key)
        try:
            return path.open("rb")
        except FileNotFoundError as exc:
            raise ObjectMissing("no object at this key") from exc
        except OSError as exc:
            raise StorageUnavailable("local storage could not be read") from exc

    def exists(self, key: str) -> bool:
        return self._path(key).is_file()

    def delete(self, key: str) -> None:
        refuse_outside("file storage")
        path = self._path(key)
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            raise StorageUnavailable("local storage could not delete") from exc

    def list(self, prefix: str) -> Iterator[ObjectInfo]:
        for path in sorted(self._root.rglob("*")):
            if path.is_symlink() or not path.is_file():
                continue
            key = path.relative_to(self._root).as_posix()
            if path.name.startswith(_PARTIAL) or not key.startswith(prefix):
                continue
            stat = path.stat()
            yield ObjectInfo(
                key=key,
                size_bytes=stat.st_size,
                last_modified=datetime.fromtimestamp(stat.st_mtime, UTC),
            )


def _write_beside(
    path: Path, content: IO[bytes], size_bytes: int, checksum_sha256: str
) -> Path:
    """The content in a file next to ``path``, proven to be the declared one."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(prefix=_PARTIAL, dir=path.parent)
    partial = Path(name)
    try:
        digest = hashlib.sha256()
        total = 0
        with os.fdopen(handle, "wb") as target:
            while chunk := content.read(_CHUNK):
                digest.update(chunk)
                total += len(chunk)
                target.write(chunk)
            target.flush()
            os.fsync(target.fileno())
        if total != size_bytes or f"sha256:{digest.hexdigest()}" != checksum_sha256:
            raise StorageConflict("content differs from its declared digest")
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    return partial


def _digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(_CHUNK):
            digest.update(chunk)
    return f"sha256:{digest.hexdigest()}"


__all__ = ["LocalDiskStorageProvider"]
