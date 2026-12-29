# ruff: noqa: E501
"""Loading and in-place refresh for search, filters, tabs and paging.

Drawing only. A list page marks a **region** and, inside it, named **parts**
(tabs, the table, the pagination). Controls that change the list (filter form,
tabs, sort and page links) stay plain links and forms, so everything works
without script. With ``list-refresh.js``, activating one fetches the same address
and replaces only the named parts in place:

* focus and typed text are kept (the filter form is not a part, so it is never
  replaced; a focused control inside a part is found again by its key);
* the address is updated (a new history entry for a deliberate change, a replaced
  one while typing), and Back returns to the previous result;
* a spinner shows only after a short delay (``delay_ms``, a setting);
* when the fetch fails the previous result stays, with "refresh failed, showing
  the last result" and a Retry button, and the address does not change;
* a redirect to another page (the sign-in) is followed in full, never swapped in.

Every word is an argument (``REFRESH_WORD_IDS``).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

from dotmac_ui.components import LIST_REFRESH

__all__ = [
    "LIST_REFRESH",
    "REFRESH_WORD_IDS",
    "DEFAULT_DELAY_MS",
    "check_words",
    "delay_ms",
]

REFRESH_WORD_IDS: Final[tuple[str, ...]] = ("refreshing", "refresh_failed", "retry")

#: Used when the host declares no delay or an unusable one.
DEFAULT_DELAY_MS: Final[int] = 300


def check_words(words: Mapping[str, str]) -> Mapping[str, str]:
    """Every word id must be declared and non-empty."""
    missing = [w for w in REFRESH_WORD_IDS if not str(words.get(w, "")).strip()]
    if missing:
        raise ValueError("undeclared refresh words: " + ", ".join(missing))
    return words


def delay_ms(value: object) -> int:
    """The spinner delay: a non-negative whole number of milliseconds, else the default."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return DEFAULT_DELAY_MS
    return value


REGISTRATION: Final[str] = """\
DONE (U2 owner): contract moved into components.py (COMPONENTS and __all__), exported by __init__.py,
                its stylesheet joined in build.py, its script listed in the manifest.
                Left for the host: load the script on the pages that draw the part.
"""
