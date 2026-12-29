"""Who makes issued documents, told where to keep them.

Each module with papers of its own gives ``document_rendering.files_wanted`` a
``Partner`` that takes the store. The link with files says which store; without
it nothing is kept and nothing is handed out."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Final, cast

WANTED_POINT: Final = "document_rendering.files_wanted"

_store: list[Callable[[], Any]] = []


def keep_issued_in(store: Callable[[], Any]) -> None:
    """``store()`` gives the files of issued documents, or None where the
    application said no storage."""
    _store[:] = [store]


def hand_out(entries: tuple[object, ...]) -> None:
    files = _store[0]() if _store else None
    if files is None:
        return
    for entry in entries:
        cast(Any, entry).target(files)


__all__ = ["WANTED_POINT", "hand_out", "keep_issued_in"]
