# ruff: noqa: E501
"""List states: empty, no match, failed. One part the shared table uses by itself.

Drawing only. A list body has three honest answers when there is no row to show,
and they must never look alike: nothing exists yet (``empty``), the filters hide
everything (``no_match``, offers Clear filters), or the list could not be loaded
(``failed``, offers Retry and is announced at once). Reading a failure as "no
records" is the worse error, so ``failed`` always wins.

The table passes two flags (``failed``, ``filtered``); the part decides the kind.
Every word is an argument; the host declares the ids in ``EMPTY_WORD_IDS``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

from dotmac_ui.components import LIST_EMPTY

__all__ = ["LIST_EMPTY", "EMPTY_WORD_IDS", "KINDS", "check_words", "list_state"]

KINDS: Final[tuple[str, ...]] = ("empty", "no_match", "failed")

#: Words the part needs, by id. ``empty`` words come with each call (they name the list).
EMPTY_WORD_IDS: Final[tuple[str, ...]] = (
    "no_match_title",
    "no_match_message",
    "failed_title",
    "failed_message",
    "clear_filters",
    "retry",
)


def list_state(*, failed: bool, filtered: bool) -> str:
    """The kind to draw for a list with no rows. A failure is never an empty list."""
    if failed:
        return "failed"
    return "no_match" if filtered else "empty"


def check_words(words: Mapping[str, str]) -> Mapping[str, str]:
    """Every word id must be declared and non-empty."""
    missing = [w for w in EMPTY_WORD_IDS if not str(words.get(w, "")).strip()]
    if missing:
        raise ValueError("undeclared list-state words: " + ", ".join(missing))
    return words


REGISTRATION: Final[str] = """\
DONE (U2 owner): contract moved into components.py (COMPONENTS and __all__), exported by __init__.py,
                its stylesheet joined in build.py, its script listed in the manifest.
                Left for the host: load the script on the pages that draw the part.
"""
