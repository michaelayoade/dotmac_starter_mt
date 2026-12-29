"""The series an application has: their names, and where their numbers end up.

An application registers one source while it starts::

    declare_series(lambda db, scope: [
        DeclaredSeries("Invoices", default=..., documents=...),
        ...
    ])

The page then shows every series, used or not, under its own name, and its next
number is searched for the way the application's own ``allocate`` does it. Pass
``**declared.search()`` to ``allocate`` and the two cannot differ.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from dotmac_kernel.cache import Scope
from sqlalchemy.orm import Session

from dotmac_numbering.documents import DocumentNumbers
from dotmac_numbering.service import HighestUsed, SeriesConfiguration, _error


@dataclass(frozen=True, slots=True)
class DeclaredSeries:
    """One series: its name, the format it starts with, and how to find the
    numbers its documents already carry (as in ``allocate``)."""

    name: str
    default: SeriesConfiguration
    documents: DocumentNumbers | None = None
    is_used: Callable[[str], bool] | None = None
    highest_used: HighestUsed | None = None

    @property
    def code(self) -> str:
        return self.default.series_code

    def search(self) -> dict[str, Any]:
        return {
            "documents": self.documents,
            "is_used": self.is_used,
            "highest_used": self.highest_used,
        }


SeriesSource = Callable[[Session, Scope], Iterable[DeclaredSeries]]
_sources: list[SeriesSource] = []


def declare_series(source: SeriesSource) -> None:
    """Asked for each page, so a name may be a setting. Safe to repeat."""
    if source not in _sources:
        _sources.append(source)


def declared_series(db: Session, scope: Scope) -> dict[str, DeclaredSeries]:
    """Every declared series of this scope by code."""
    found: dict[str, DeclaredSeries] = {}
    for source in _sources:
        for series in source(db, scope):
            if series.code in found:
                raise _error(
                    "series_declared_twice",
                    "Two sources declare the same series.",
                    series_code=series.code,
                )
            found[series.code] = series
    return found


__all__ = ["DeclaredSeries", "SeriesSource", "declare_series", "declared_series"]
