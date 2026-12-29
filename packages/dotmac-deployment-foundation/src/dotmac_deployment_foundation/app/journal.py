"""What one environment is running and what is being done to it, on disk.

`state.json` is replaced atomically and synced before every step and after it,
so a killed process or a reboot finds the step it was in. A reserve file is
released when the disk is full, so that going back can still be recorded.
"""

from __future__ import annotations

import json
import os
import time
from contextlib import suppress
from pathlib import Path
from typing import Any

from ..errors import PreconditionFailed

RESERVE_BYTES = 256 * 1024


class Journal:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = folder / "state.json"
        self.reserve = folder / ".reserve"
        if not self.reserve.exists():
            with suppress(OSError):
                write_private(self.reserve, "0" * RESERVE_BYTES)

    def read(self) -> dict[str, Any]:
        try:
            text = self.path.read_text("utf-8")
        except FileNotFoundError:
            return {"current": None, "previous": None, "prepared": None, "run": None}
        try:
            state = json.loads(text)
            if not isinstance(state, dict) or "current" not in state:
                raise ValueError("shape")
        except ValueError:
            # Guessing here would deploy over an unknown state.
            raise PreconditionFailed(
                f"{self.path} cannot be read; nothing is done until it is repaired"
            ) from None
        return state

    def write(self, state: dict[str, Any]) -> None:
        text = json.dumps(state, indent=1)
        try:
            write_private(self.path, text)
        except OSError:
            if not self.reserve.exists():
                raise
            self.reserve.unlink()
            write_private(self.path, text)

    def note(self, event: str, **facts: Any) -> None:
        """One line of history. Best effort: the state file is the record."""
        line = json.dumps({"at": int(time.time()), "event": event, **facts})
        with suppress(OSError):
            fd = os.open(
                self.folder / "history.jsonl",
                os.O_WRONLY | os.O_APPEND | os.O_CREAT,
                0o600,
            )
            with os.fdopen(fd, "a", encoding="utf-8") as handle:
                handle.write(line + "\n")


def write_private(path: Path, text: str) -> None:
    """Atomically replace `path` with `text`, mode 0600, synced."""
    part = path.with_name(f"{path.name}.part")
    with suppress(FileNotFoundError):
        part.unlink()
    fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(part, path)
    except BaseException:
        with suppress(OSError):
            part.unlink()
        raise
    folder = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)
