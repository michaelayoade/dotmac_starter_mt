"""Which applications there are: every folder of ``app/`` with a list of its own.

Everything that looks at "every application" asks here, so a new folder is
looked at without a line anywhere else. It imports nothing of Starter: a script
outside the environment runs this file by its path."""

from __future__ import annotations

from pathlib import Path
from typing import Final

ROOT: Final = Path(__file__).resolve().parents[2]
#: What is composed beside them and has no list: the whole of Starter, the
#: example with every module, and the control plane's example.
_REFERENCES: Final = ("app", "app.example", "example_control")


def applications(root: Path = ROOT) -> tuple[str, ...]:
    """The package of every application: ``app.erp``."""
    folders = (one.parent.name for one in root.glob("app/*/application.py"))
    return tuple(sorted(f"app.{name}" for name in folders if name != "frame"))


def composed(ending: str, root: Path = ROOT) -> tuple[str, ...]:
    """The module ``ending`` (``main``, ``assembly``) of everything composed in
    the tree at ``root``."""
    return tuple(f"{name}.{ending}" for name in (*_REFERENCES, *applications(root)))


__all__ = ["ROOT", "applications", "composed"]
