"""``restore.mark``: says that data went back in time.

It lies in the app's key folder, outside the database and never in its backup.
Copying between apps keeps the mark a person confirmed; after a restore the new
one differs, so copying stops and everything is read again instead of skipped.
Every restore writes a new one before the app starts. It is not a secret.
"""

from __future__ import annotations

import os
import secrets
from pathlib import Path
from typing import Final

from .errors import StepFailed

APP_KEY_ROOT: Final = "/etc/dotmac/app-keys"


def write_restore_mark(key_dir: Path) -> bool:
    """A new mark in ``<key_dir>/web``. False when the app has no key folder
    there; a folder that cannot be written stops the restore."""
    folder = key_dir / "web"
    if not folder.is_dir():
        return False
    part = folder / "restore.mark.part"
    try:
        part.unlink(missing_ok=True)
        fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        with os.fdopen(fd, "w", encoding="ascii") as handle:
            os.fchmod(handle.fileno(), 0o644)
            handle.write(secrets.token_urlsafe(24) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(part, folder / "restore.mark")
    except OSError:
        raise StepFailed(
            "restore", f"the restore mark could not be written in {folder}"
        ) from None
    return True


__all__ = ["APP_KEY_ROOT", "write_restore_mark"]
