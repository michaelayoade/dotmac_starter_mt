"""Atomic private files, and the check that a file is the administrator's."""

from __future__ import annotations

import json
import os
import stat
from contextlib import suppress
from pathlib import Path
from typing import Any

from .refusal import Refusal


def write_private(path: Path, data: bytes, mode: int = 0o600) -> None:
    """Replace `path` atomically and durably; never follows a symlink."""
    part = path.with_name(f".{path.name}.{os.getpid()}.part")
    with suppress(FileNotFoundError):
        part.unlink()
    fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(part, path)
    finally:
        if os.path.lexists(part):
            os.unlink(part)
    folder = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)


def write_json(path: Path, value: Any) -> None:
    write_private(path, json.dumps(value, indent=1).encode())


def read_json(path: Path) -> Any:
    """None when absent; a file that cannot be read stops the agent."""
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        raise Refusal("state_unreadable") from None


def private_dir(path: Path) -> Path:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid():
        raise Refusal("state_unsafe")
    if info.st_mode & 0o077:
        raise Refusal("state_unsafe")
    return path


def require_owned(path: Path, owner_uid: int) -> None:
    """Owned by `owner_uid` (root on a server) and writable by nobody else."""
    try:
        info = path.lstat()
    except OSError:
        raise Refusal("server_file_missing") from None
    if stat.S_ISLNK(info.st_mode) or info.st_uid != owner_uid:
        raise Refusal("server_file_unsafe")
    if info.st_mode & 0o022:
        raise Refusal("server_file_unsafe")
