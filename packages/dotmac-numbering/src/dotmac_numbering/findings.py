"""Duplicate and unreadable document numbers. Reads only."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from dotmac_kernel.cache import Scope
from sqlalchemy.orm import Session

from dotmac_numbering.documents import DocumentNumbers, reading_pattern
from dotmac_numbering.service import (
    FormatRow,
    NumberingError,
    SeriesRow,
    _later_looks,
    _series_or_default,
)


@dataclass(frozen=True, slots=True)
class Finding:
    """One thing wrong with the stored numbers of a series.

    ``duplicate``: the same value of one period on more than one document, or
    under two spellings. ``unreadable``: numbers with the series' prefix that do
    not have its format (``period_key`` is empty). ``not_configured``: the
    declared series does not exist and has no default, so nothing was read.
    """

    series_code: str
    kind: str
    period_key: str
    numbers: tuple[str, ...]


def _period(series: SeriesRow | FormatRow, match: object) -> str:
    if series.reset_policy == "never":
        return "*"
    year = int(match["year"])  # type: ignore[index]
    if year < 100:
        year += 2000
    if series.reset_policy == "yearly":
        return f"{year:04d}"
    return f"{year:04d}-{match['month']}"  # type: ignore[index]


def _numbers(
    db: Session, scope: Scope, documents: DocumentNumbers, prefixes: set[str]
) -> Iterable[str]:
    """Every stored number once per document, though two formats of the series
    begin alike."""
    done: list[str] = []
    for prefix in sorted(prefixes, key=len):
        if any(prefix.startswith(shorter) for shorter in done):
            continue
        done.append(prefix)
        yield from documents.numbers(db, scope, prefix)


def _of_one(db: Session, scope: Scope, documents: DocumentNumbers) -> Iterable[Finding]:
    try:
        series = _series_or_default(db, scope, documents.series_code, documents)
    except NumberingError as refused:
        if refused.code != "numbering.series_not_configured":
            raise
        yield Finding(documents.series_code, "not_configured", "", ())
        return
    looks = [
        (look, reading_pattern(look))
        for look in (*_later_looks(db, scope, documents.series_code), series)
    ]
    by_value: dict[tuple[str, int], list[str]] = {}
    unreadable: list[str] = []
    for number in _numbers(db, scope, documents, {look.prefix for look, _ in looks}):
        for look, pattern in looks:
            if match := pattern.fullmatch(number):
                key = (_period(look, match), int(match["value"]))
                by_value.setdefault(key, []).append(number)
                break
        else:
            unreadable.append(number)
    for (period, _), numbers in sorted(by_value.items()):
        if len(numbers) > 1:
            yield Finding(
                documents.series_code, "duplicate", period, tuple(sorted(numbers))
            )
    if unreadable:
        yield Finding(
            documents.series_code, "unreadable", "", tuple(sorted(unreadable))
        )


def numbering_findings(
    db: Session, *, scope: Scope, documents: Iterable[DocumentNumbers]
) -> list[Finding]:
    """Every finding for the declared series of one scope."""
    return [
        finding for declared in documents for finding in _of_one(db, scope, declared)
    ]


__all__ = ["Finding", "numbering_findings"]
