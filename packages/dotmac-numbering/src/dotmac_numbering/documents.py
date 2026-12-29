"""An application's one declaration of where a series' numbers end up.

The application says how to look; the module says what to look for and reads
what comes back. The same declaration serves allocation, preview and the report
of duplicate and unreadable numbers, so no application parses a number itself.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING, Any, Final

if TYPE_CHECKING:
    from dotmac_kernel.cache import Scope
    from sqlalchemy.orm import Session

    from dotmac_numbering.service import SeriesConfiguration

#: Used values asked for at a time.
PORTION: Final[int] = 1000
#: A longer run of digits is a time stamp or a reference, not a counter value.
MAX_VALUE_DIGITS: Final[int] = 12


@dataclass(frozen=True, slots=True)
class UsedQuery:
    """Which values of one period the module wants to hear about.

    ``pattern`` is anchored, its single capturing group is the counter value,
    and it reads the same in PostgreSQL (``~``, ``regexp_match``) and in
    Python. ``head`` is literal text every such number begins with, for an
    index or ``LIKE``. Answer with the values ``>= start`` in ascending order,
    at most ``limit`` of them::

        SELECT DISTINCT (regexp_match(number, :pattern))[1]::bigint AS value
          FROM documents
         WHERE starts_with(number, :head) AND number ~ :pattern
           AND (regexp_match(number, :pattern))[1]::bigint >= :start
         ORDER BY value LIMIT :limit
    """

    period_key: str
    head: str
    pattern: str
    start: int
    limit: int


@dataclass(frozen=True, slots=True)
class DocumentNumbers:
    """Where the numbers of one series are stored.

    ``used_values`` answers a ``UsedQuery``. ``numbers`` yields every stored
    number beginning with ``head``, one per document, for the report. ``default``
    is the format of a series that has not been created yet.

    ``taken``, when given, gets exact number texts and answers those it has on a
    document, spelled as it got them. The module then writes the texts itself
    and asks by equality, which an ordinary index on the number serves. It does
    so only when every year and month shown in the number also restarts the
    counter; any other format is asked through ``used_values``.
    """

    series_code: str
    used_values: Callable[[Session, Scope, UsedQuery], Sequence[int]]
    numbers: Callable[[Session, Scope, str], Iterable[str]]
    default: SeriesConfiguration | None = None
    taken: Callable[[Session, Scope, Sequence[str]], Iterable[str]] | None = None


def _parts(series: Any, year: str, month: str, value: str) -> list[str]:
    """The pattern's parts in the order ``format_number`` writes them."""
    parts: list[str] = []
    if series.prefix:
        parts.append(re.escape(series.prefix))
    if series.include_year:
        parts.append(year)
    if series.include_month:
        if series.include_year and series.join_year_month:
            parts[-1] += month
        else:
            parts.append(month)
    parts.append(value)
    if series.suffix:
        parts.append(re.escape(series.suffix))
    return parts


def _digits(series: Any) -> str:
    return rf"\d{{{series.min_digits},{max(series.min_digits, MAX_VALUE_DIGITS)}}}"


def used_query(
    series: Any, *, period_key: str, reference_date: date, start: int, limit: int
) -> UsedQuery:
    """The question for one period: only what the counter of that period issues."""
    two = series.year_digits == 2
    year = f"{reference_date.year % 100:02d}" if two else f"{reference_date.year:04d}"
    month = f"{reference_date.month:02d}"
    # A part the counter does not restart on may hold any year or month.
    if series.reset_policy == "never":
        year = r"\d{2}" if two else r"\d{4}"
    if series.reset_policy != "monthly":
        month = r"(?:0[1-9]|1[0-2])"
    value = f"({_digits(series)})"
    parts = _parts(series, year, month, value)
    separator = re.escape(series.separator)
    head = ""
    for text in _literal_parts(series, reference_date):
        head += text + series.separator
    return UsedQuery(
        period_key=period_key,
        head=head,
        pattern=f"^{separator.join(parts)}$",
        start=start,
        limit=limit,
    )


def _literal_parts(series: Any, reference_date: date) -> list[str]:
    """The leading parts that are the same for every number of the period."""
    literal = [series.prefix] if series.prefix else []
    if not series.include_year or series.reset_policy == "never":
        return literal
    year = reference_date.year
    text = f"{year % 100:02d}" if series.year_digits == 2 else f"{year:04d}"
    month = f"{reference_date.month:02d}"
    joined = series.include_month and series.join_year_month
    if series.reset_policy != "monthly" or not series.include_month:
        # A joined month makes the year's part differ from month to month.
        return literal if joined else [*literal, text]
    return [*literal, text + month] if joined else [*literal, text, month]


def reading_pattern(series: Any) -> re.Pattern[str]:
    """Any number of this series, whichever its period, with its parts named."""
    year = r"(?P<year>\d{2})" if series.year_digits == 2 else r"(?P<year>\d{4})"
    parts = _parts(
        series, year, r"(?P<month>0[1-9]|1[0-2])", f"(?P<value>{_digits(series)})"
    )
    return re.compile(re.escape(series.separator).join(parts))


def first_free(
    ask: Callable[[int], Sequence[int]], start: int, *, limit: int = PORTION
) -> int:
    """The first value from ``start`` that ``ask`` does not report as used."""
    value = start
    while True:
        answered = list(ask(value))
        before = value
        for used in sorted(answered):
            if used == value:
                value += 1
            elif used > value:
                return value
        # A short portion was the whole answer; no progress means no gap left
        # to find in it.
        if len(answered) < limit or value == before:
            return value


__all__ = [
    "MAX_VALUE_DIGITS",
    "PORTION",
    "DocumentNumbers",
    "UsedQuery",
    "first_free",
    "reading_pattern",
    "used_query",
]
