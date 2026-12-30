"""Give a used series another format.

The app keeps asking for the same series code. Numbers given out keep the
format they were given in, the counter goes on, and `allocate` passes over any
text the series gave out before, also when an old format comes back.

A change begins with the next number, or with documents dated from a day on.
One change may wait for its day at a time, and may be withdrawn until then.
"""

from __future__ import annotations

from dataclasses import dataclass, fields, replace
from datetime import date, datetime
from typing import Any, cast

from dotmac_kernel.cache import Scope, TenantScope
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from dotmac_numbering.models import PlatformSeriesFormat, SeriesFormat
from dotmac_numbering.service import (
    FormatRow,
    NumberingError,
    SeriesConfiguration,
    SeriesRow,
    _error,
    _in_effect,
    _later_looks,
    _models,
    _require_series,
    _tenant_filter,
)


@dataclass(frozen=True, slots=True)
class FormatChange:
    """One change of a series' format, as recorded."""

    revision: int
    effective_from: date | None
    withdraws: int | None
    before: SeriesConfiguration
    after: SeriesConfiguration
    changed_by: str
    changed_by_name: str
    changed_at: datetime


def configuration_of(
    row: SeriesRow | FormatRow | SeriesConfiguration,
) -> SeriesConfiguration:
    if isinstance(row, SeriesConfiguration):
        return row
    values: dict[str, Any] = {
        field.name: getattr(row, field.name) for field in fields(SeriesConfiguration)
    }
    for flag in ("include_year", "include_month", "join_year_month"):
        values[flag] = bool(values[flag])
    return SeriesConfiguration(**values)


def _model(scope: Scope) -> type[SeriesFormat] | type[PlatformSeriesFormat]:
    _models(scope)  # refuses an unknown scope
    return SeriesFormat if isinstance(scope, TenantScope) else PlatformSeriesFormat


def _rows(db: Session, scope: Scope, series_code: str) -> list[FormatRow]:
    model = _model(scope)
    stmt = (
        select(model).where(model.series_code == series_code).order_by(model.revision)
    )
    return cast(list[FormatRow], list(db.scalars(_tenant_filter(stmt, scope, model))))


def format_changes(
    db: Session, *, scope: Scope, series_code: str
) -> list[FormatChange]:
    """Every change of this series' format, oldest first."""
    standing = [configuration_of(_require_series(db, scope, series_code))]
    changes = []
    for row in _rows(db, scope, series_code):
        before, after = standing[-1], configuration_of(row)
        if row.withdraws is not None:
            # Always the newest one: only one waits at a time.
            before = standing.pop()
            after = standing[-1]
        else:
            standing.append(after)
        changes.append(
            FormatChange(
                revision=row.revision,
                effective_from=row.effective_from,
                withdraws=row.withdraws,
                before=before,
                after=after,
                changed_by=row.changed_by,
                changed_by_name=row.changed_by_name,
                changed_at=row.changed_at,
            )
        )
    return changes


def format_on(
    db: Session, *, scope: Scope, series_code: str, reference_date: date
) -> SeriesConfiguration:
    """How the numbers of this date look."""
    series = _require_series(db, scope, series_code)
    look, _ = _in_effect(db, scope, series, reference_date)
    return configuration_of(look)


def planned_format(
    db: Session, *, scope: Scope, series_code: str, on: date
) -> tuple[date, SeriesConfiguration] | None:
    """The format that waits for a day after ``on``, if there is one."""
    for row in _later_looks(db, scope, series_code):
        if row.effective_from is not None and row.effective_from > on:
            return row.effective_from, configuration_of(row)
    return None


def series_version(db: Session, *, scope: Scope, series_code: str) -> str:
    """Changes with everything a person does to the series, and with nothing the
    allocator does. Two people who edit at once are told apart by it."""
    model = _model(scope)
    *_, repair_model = _models(scope)
    revision = db.scalar(
        _tenant_filter(
            select(func.coalesce(func.max(model.revision), 0)).where(
                model.series_code == series_code
            ),
            scope,
            model,
        )
    )
    moves = db.scalar(
        _tenant_filter(
            select(func.count())
            .select_from(repair_model)
            .where(
                repair_model.series_code == series_code,
                repair_model.repaired_by_name.is_not(None),
            ),
            scope,
            repair_model,
        )
    )
    return f"{revision}.{moves}"


def hold_series(
    db: Session, *, scope: Scope, series_code: str, seen: str | None
) -> SeriesRow:
    """Lock the series, and refuse unless it is still as the person saw it."""
    series = _require_series(db, scope, series_code, lock=True)
    if seen is not None and seen != series_version(
        db, scope=scope, series_code=series_code
    ):
        raise _error(
            "changed_meanwhile",
            "Someone else changed this series meanwhile. Check it and save again.",
            series_code=series_code,
        )
    return series


def _add(
    db: Session,
    scope: Scope,
    series: SeriesRow,
    configuration: SeriesConfiguration,
    **values: object,
) -> None:
    rows = _rows(db, scope, series.series_code)
    model = _model(scope)
    row = model(
        revision=rows[-1].revision + 1 if rows else 1,
        **{
            field.name: (int(value) if isinstance(value, bool) else value)
            for field in fields(SeriesConfiguration)
            for value in (getattr(configuration, field.name),)
        },
        **values,
    )
    if isinstance(scope, TenantScope):
        cast(SeriesFormat, row).tenant_id = scope.tenant_id
    db.add(row)
    # A transaction that already read the old format cannot lock the series
    # now: it is refused and tried again, rather than numbering in the old one.
    series_model, *_ = _models(scope)
    db.execute(
        update(series_model)
        .where(series_model.id == series.id)
        .values(updated_at=func.now())
    )
    db.flush()


def change_format(
    db: Session,
    *,
    scope: Scope,
    configuration: SeriesConfiguration,
    on: date,
    changed_by: str,
    changed_by_name: str,
    effective_from: date | None = None,
    seen: str | None = None,
) -> tuple[SeriesConfiguration, SeriesConfiguration]:
    """Let the series' numbers look like ``configuration`` from the next number,
    or for documents dated ``effective_from`` and later. Returns the format
    before and after.

    ``on`` is the day of the change. ``seen`` is the ``series_version`` the
    person was shown; without it nothing is compared. The start value stays the
    series' own. Nothing already given out changes.
    """
    code = configuration.series_code
    series = hold_series(db, scope=scope, series_code=code, seen=seen)
    if series.strict_identity:
        raise _error("immutable_series", "The format of this series is fixed.")
    if effective_from is not None and effective_from <= on:
        raise _error("date_not_ahead", "The date must be later than today.")
    waiting = planned_format(db, scope=scope, series_code=code, on=on)
    if waiting is not None:
        raise _error(
            "format_planned",
            "Another format already waits for its day. Withdraw it first.",
        )
    look, _ = _in_effect(db, scope, series, effective_from or on)
    before = configuration_of(look)
    after = replace(configuration, start_value=before.start_value)
    after.validate()
    if after == before:
        raise _error("nothing_changed", "Nothing was changed.")
    _add(
        db,
        scope,
        series,
        after,
        effective_from=effective_from,
        changed_by=changed_by,
        changed_by_name=changed_by_name,
    )
    return before, after


def withdraw_format(
    db: Session,
    *,
    scope: Scope,
    series_code: str,
    on: date,
    changed_by: str,
    changed_by_name: str,
    seen: str | None = None,
) -> tuple[SeriesConfiguration, SeriesConfiguration]:
    """Take back the format that waits for its day. Returns that format and the
    one that stays. A number already given for a later date keeps its text."""
    series = hold_series(db, scope=scope, series_code=series_code, seen=seen)
    for row in _later_looks(db, scope, series_code):
        if row.effective_from is not None and row.effective_from > on:
            break
    else:
        raise _error("no_planned_format", "No format waits for its day.")
    planned = configuration_of(row)
    _add(
        db,
        scope,
        series,
        planned,
        withdraws=row.revision,
        changed_by=changed_by,
        changed_by_name=changed_by_name,
    )
    look, _ = _in_effect(db, scope, series, on)
    return planned, configuration_of(look)


__all__ = [
    "FormatChange",
    "NumberingError",
    "change_format",
    "configuration_of",
    "format_changes",
    "format_on",
    "hold_series",
    "planned_format",
    "series_version",
    "withdraw_format",
]
