"""Configure a series, allocate from it, repair it. One engine, both planes.

The plane is chosen by the `Scope` value the caller passes and by nothing else.

## At-most-once is the kernel's, not ours

Replay, fingerprint comparison and the concurrent-key race belong to
`dotmac_kernel.idempotency` and to no one else (hard rule 23). This module
calls `execute_once` / `execute_once_platform` and keeps the allocation receipt
as DOMAIN evidence — what number was issued, for which period, against which
business date — never as a second replay mechanism.

That is not a formality. A hand-rolled "look up the receipt, then allocate"
has a hole the kernel does not: two concurrent calls with the same key both
miss the lookup, both allocate, and the loser raises `IntegrityError` instead
of replaying the winner. The kernel runs the operation inside a savepoint and
converts exactly that race into a replay-or-conflict.

## What this owner refuses

* to read a clock for a business decision — `reference_date` is required;
* to read settings or the environment — configuration is a row;
* to invent a series — an unconfigured code fails closed;
* to commit — allocation joins the caller's transaction;
* to rewind a counter or rewrite a receipt.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Final, TypeVar, cast
from uuid import uuid4

from dotmac_kernel.audit_record import audience_asking
from dotmac_kernel.cache import PlatformScope, Scope, TenantScope
from dotmac_kernel.commands import HELD_BY_COMPANY
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.transactions import conflict_savepoint
from dotmac_kernel.web_surfaces import STAFF
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.sql import Select

from dotmac_numbering.documents import (
    MAX_VALUE_DIGITS,
    PORTION,
    DocumentNumbers,
    first_free,
    used_query,
)
from dotmac_numbering.models import (
    NO_PERIOD,
    RESET_POLICIES,
    AllocationReceipt,
    NumberSeries,
    PlatformAllocationReceipt,
    PlatformNumberSeries,
    PlatformSeriesCounter,
    PlatformSeriesFormat,
    PlatformSeriesRepair,
    SeriesCounter,
    SeriesFormat,
    SeriesRepair,
)
from dotmac_numbering.restore import EARLIER, PastRestore, past_restore

SeriesRow = NumberSeries | PlatformNumberSeries
FormatRow = SeriesFormat | PlatformSeriesFormat
CounterRow = SeriesCounter | PlatformSeriesCounter
ModelSet = tuple[
    type[NumberSeries] | type[PlatformNumberSeries],
    type[SeriesCounter] | type[PlatformSeriesCounter],
    type[AllocationReceipt] | type[PlatformAllocationReceipt],
    type[SeriesRepair] | type[PlatformSeriesRepair],
]
_Row = TypeVar("_Row", bound=tuple[Any, ...])

MAX_VALUE: Final[int] = 10**15
MAX_DIGITS: Final[int] = 18

#: Kernel idempotency scope, namespaced to this module so a key spent here can
#: never collide with a product's own.
ALLOCATE_SCOPE: Final[str] = "numbering.allocate"

#: How many used numbers one allocation asks about before it gives up.
MAX_SKIPS: Final[int] = 1000

#: The highest value already used in a period: a number the caller knows, or a
#: lookup by period key.
HighestUsed = int | Callable[[str], int | None]


class NumberingError(Exception):
    """Fail-closed numbering error with a stable code."""

    def __init__(self, code: str, message: str, **details: object) -> None:
        super().__init__(message)
        self.code = f"numbering.{code}"
        self.message = message
        self.details = dict(details)


def _error(code: str, message: str, **details: object) -> NumberingError:
    return NumberingError(code, message, **details)


#: What a person reads where a number is held after a restore (D-1902).
RESTORE_HELD: Final = (
    "After the restore: say the last number given, under Document numbering"
)


class NumberingHeld(NumberingError, ConflictError):
    """No number until a person has answered after a restore. A conflict, so
    the sentence reaches whoever pressed."""

    def __init__(self, series_code: str, said: str = RESTORE_HELD) -> None:
        super().__init__("restore_not_answered", said, series_code=series_code)


def _held(db: Session, series_code: str) -> NumberingHeld:
    """What to do is said to staff and jobs; a customer or a reseller reads that
    the company holds it up."""
    if audience_asking(db) in (None, STAFF):
        return NumberingHeld(series_code)
    return NumberingHeld(series_code, HELD_BY_COMPANY)


# ── Configuration ───────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class SeriesConfiguration:
    """A validated series definition.

    Typed rather than a dict so a consumer configures a series through this
    owner instead of writing `mod_numbering` tables directly — which is what
    the first draft of this module forced them to do.
    """

    series_code: str
    prefix: str = ""
    suffix: str = ""
    separator: str = "-"
    min_digits: int = 6
    include_year: bool = False
    year_digits: int = 4
    include_month: bool = False
    reset_policy: str = "never"
    start_value: int = 1
    #: Year and month with no separator between them: ``EXP-202612-0001``.
    join_year_month: bool = False

    def validate(self) -> None:
        if not self.series_code or len(self.series_code) > 80:
            raise _error(
                "invalid_series_code", "A series code is required, max 80 characters."
            )
        for field, maximum in (("prefix", 32), ("suffix", 32), ("separator", 8)):
            value = getattr(self, field)
            if not isinstance(value, str) or len(value) > maximum or "\x00" in value:
                raise _error(
                    "invalid_format_field",
                    f"At most {maximum} ordinary characters.",
                    field=field,
                )
        if self.reset_policy not in RESET_POLICIES:
            raise _error(
                "unknown_reset_policy",
                "A series must declare a registered reset policy.",
                reset_policy=self.reset_policy,
                registered=list(RESET_POLICIES),
            )
        if not 1 <= self.min_digits <= MAX_DIGITS:
            raise _error(
                "invalid_min_digits",
                f"Digit width must be between 1 and {MAX_DIGITS}.",
                min_digits=self.min_digits,
            )
        if self.year_digits not in (2, 4):
            raise _error(
                "invalid_year_digits",
                "Year width must be 2 or 4.",
                year_digits=self.year_digits,
            )
        if self.start_value < 1 or self.start_value >= MAX_VALUE:
            raise _error(
                "invalid_start_value",
                "Start value must be positive and below the maximum.",
                start_value=self.start_value,
            )
        # Reset/format coherence. A yearly-resetting series that does not print
        # the year reuses the same string every January — the number stops
        # identifying the document, and the receipt's period is the only thing
        # that still distinguishes them.
        if self.reset_policy == "yearly" and not self.include_year:
            raise _error(
                "incoherent_reset",
                "A yearly-resetting series must include the year in the "
                "number, or every year reissues the same strings.",
            )
        if self.reset_policy == "monthly" and not (
            self.include_year and self.include_month
        ):
            raise _error(
                "incoherent_reset",
                "A monthly-resetting series must include both year and month "
                "in the number, or every month reissues the same strings.",
            )
        if self.include_month and not self.include_year:
            raise _error(
                "incoherent_format",
                "A month without a year is ambiguous across years.",
            )
        if self.join_year_month and not (self.include_year and self.include_month):
            raise _error(
                "incoherent_format",
                "Year and month together needs both the year and the month.",
            )


#: Fields that shape what a rendered number LOOKS like, or which period it
#: belongs to. Once a series has a counter or a receipt, changing one of these
#: can reproduce a number already issued — a new period scheme restarts at the
#: start value, and the value-and-period unique key cannot see that the string
#: collides. They freeze; `uq_..._rendered` is the backstop if one ever slips.
IDENTITY_SHAPING_FIELDS: Final[tuple[str, ...]] = (
    "prefix",
    "suffix",
    "separator",
    "min_digits",
    "include_year",
    "year_digits",
    "include_month",
    "join_year_month",
    "reset_policy",
)


def _series_has_history(db: Session, scope: Scope, series_code: str) -> bool:
    """True once the series has a counter or a receipt.

    Either is enough: a counter means a number may already have been rendered
    even if the receipt was rolled back with its caller. A series with a later
    format counts as used: its own row no longer decides how numbers look.
    """
    if _later_looks(db, scope, series_code):
        return True
    _, counter_model, receipt_model, _ = _models(scope)
    for model in (counter_model, receipt_model):
        stmt = select(model.id).where(model.series_code == series_code).limit(1)
        if db.execute(_tenant_filter(stmt, scope, model)).first() is not None:
            return True
    return False


def configure_series(
    db: Session, *, scope: Scope, configuration: SeriesConfiguration
) -> NumberSeries | PlatformNumberSeries:
    """Create or update a series definition.

    Configuration is deliberately separate from counter state: this can never
    move a counter, and allocation can never reconfigure a series. Updating a
    definition does not retro-format any issued number, because a receipt
    stores the formatted string rather than re-deriving it.
    """
    configuration.validate()
    existing = _find_series(db, scope, configuration.series_code, lock=True)
    if existing is not None:
        _assert_safe_transition(db, scope, existing, configuration)
    target = existing
    if target is None:
        target = _new_series(scope, configuration.series_code)
        db.add(target)
    _write_configuration(target, configuration)
    db.flush()
    return cast(SeriesRow, target)


def ensure_series(
    db: Session, *, scope: Scope, configuration: SeriesConfiguration
) -> NumberSeries | PlatformNumberSeries:
    """The series under this code, created from ``configuration`` if absent.

    For a caller that declares a default: a series that already exists is
    returned as it is and never reconfigured, including one somebody else
    created while this call was running.
    """
    configuration.validate()
    existing = _find_series(db, scope, configuration.series_code)
    if existing is not None:
        return existing
    target = _new_series(scope, configuration.series_code)
    _write_configuration(target, configuration)
    try:
        with conflict_savepoint(db):
            db.add(target)
            db.flush()
    except IntegrityError:
        return _require_series(db, scope, configuration.series_code)
    return target


def _new_series(scope: Scope, series_code: str) -> SeriesRow:
    if isinstance(scope, TenantScope):
        return NumberSeries(tenant_id=scope.tenant_id, series_code=series_code)
    if isinstance(scope, PlatformScope):
        return PlatformNumberSeries(series_code=series_code)
    raise _error(
        "unknown_scope",
        "An explicit TenantScope or PlatformScope is required.",
        scope=type(scope).__name__,
    )


def _write_configuration(target: SeriesRow, configuration: SeriesConfiguration) -> None:
    for field in (
        "prefix",
        "suffix",
        "separator",
        "min_digits",
        "year_digits",
        "reset_policy",
        "start_value",
    ):
        setattr(target, field, getattr(configuration, field))
    target.include_year = int(configuration.include_year)
    target.include_month = int(configuration.include_month)
    target.join_year_month = int(configuration.join_year_month)


def _assert_safe_transition(
    db: Session,
    scope: Scope,
    existing: SeriesRow,
    configuration: SeriesConfiguration,
) -> None:
    """Refuse a reconfiguration that could reissue an existing number.

    Before the series has handed anything out, any change is safe. Afterwards
    the identity-shaping fields are frozen: `change_format` gives the series a
    later format beside this one, so what issued the old numbers stays known.

    `start_value` is deliberately NOT frozen — it seeds counters for periods
    that have not begun, and cannot move one that has.
    """
    if existing.strict_identity:
        from dotmac_numbering.replacement import _configuration

        if _configuration(existing) != configuration:
            raise _error(
                "immutable_series",
                "A strict series identity is immutable from creation.",
            )
        return
    changed = [
        field
        for field in IDENTITY_SHAPING_FIELDS
        if _normalise(getattr(existing, field))
        != _normalise(getattr(configuration, field))
    ]
    if changed and _series_has_history(db, scope, configuration.series_code):
        raise _error(
            "unsafe_configuration_change",
            "This series has already allocated, so the fields that shape its "
            "numbers are frozen. Changing them could reproduce a number "
            "already issued. Give it a later format with change_format.",
            series_code=configuration.series_code,
            frozen_fields=changed,
        )


def _normalise(value: object) -> object:
    """`include_year` is an int column and a bool on the configuration."""
    return int(value) if isinstance(value, bool) else value


# ── Periods and formatting ──────────────────────────────────────────────────


def period_for(reference_date: date, reset_policy: str) -> str:
    """The period key a date belongs to.

    Zero-padded and lexically ordered, so `"2026-02" > "2026-01"` and
    `"2027" > "2026"` both hold. Never null: a non-resetting series uses `*`,
    so every unique key that includes the period is total.
    """
    if reset_policy == "never":
        return NO_PERIOD
    if reset_policy == "yearly":
        return f"{reference_date.year:04d}"
    if reset_policy == "monthly":
        return f"{reference_date.year:04d}-{reference_date.month:02d}"
    raise _error(
        "unknown_reset_policy",
        "A series must declare a registered reset policy.",
        reset_policy=reset_policy,
        registered=list(RESET_POLICIES),
    )


def _joined(
    look: NumberSeries | PlatformNumberSeries | FormatRow | SeriesConfiguration,
    year: str,
    month: str,
    digits: str,
) -> str:
    segments: list[str] = []
    if look.prefix:
        segments.append(look.prefix)
    if look.include_year:
        segments.append(year)
    if look.include_month:
        if look.include_year and look.join_year_month:
            segments[-1] += month
        else:
            segments.append(month)
    segments.append(digits)
    if look.suffix:
        segments.append(look.suffix)
    return look.separator.join(segments)


def format_number(
    series: NumberSeries | PlatformNumberSeries | FormatRow | SeriesConfiguration,
    *,
    value: int,
    reference_date: date,
) -> str:
    """The one formatter, shared by allocation and preview."""
    if value < 1:
        raise _error(
            "invalid_value", "A formatted value must be positive.", value=value
        )
    return _written(series, value, reference_date, series.min_digits)


def _written(series: Any, value: int, reference_date: date, digits: int) -> str:
    """A number of this format, its value written in at least ``digits``."""
    year = reference_date.year
    return _joined(
        series,
        f"{year % 100:02d}" if series.year_digits == 2 else f"{year:04d}",
        f"{reference_date.month:02d}",
        str(value).zfill(digits),
    )


def number_pattern(configuration: SeriesConfiguration) -> str:
    """The format in one line, such as ``INV-{YYYY}-{MM}-{0000}``."""
    return _joined(
        configuration,
        "{YY}" if configuration.year_digits == 2 else "{YYYY}",
        "{MM}",
        "{" + "0" * configuration.min_digits + "}",
    )


def _preview_value(
    db: Session,
    *,
    scope: Scope,
    series_code: str,
    reference_date: date,
    proposed: SeriesConfiguration | None = None,
    default: SeriesConfiguration | None = None,
    documents: DocumentNumbers | None = None,
    is_used: Callable[[str], bool] | None = None,
    highest_used: HighestUsed | None = None,
    max_skips: int = MAX_SKIPS,
    starting: int | None = None,
) -> tuple[SeriesRow | FormatRow | SeriesConfiguration, int]:
    """The format and the counter value ``preview`` writes its number from."""
    # No lock: preview decides nothing and writes nothing, so a concurrent
    # reconfiguration merely means the preview was a moment stale.
    series = _series_or_default(db, scope, series_code, documents, default)
    look, changed = _in_effect(db, scope, series, reference_date)
    if proposed is not None:
        proposed.validate()
        look, changed = proposed, True
    period = period_for(reference_date, look.reset_policy)
    counter = _find_counter(db, scope, series_code, period)
    first = starting or int(
        counter.next_value if counter is not None else look.start_value
    )
    moved = _past_restore(db, scope, series_code, period, counter, first)
    if moved is not None and moved.asks:
        raise NumberingHeld(series_code)
    value, _, _, _, _ = _next_free(
        db,
        scope,
        look,
        changed=changed,
        period_key=period,
        reference_date=reference_date,
        first=first if moved is None else moved.next_value,
        used_values=_used_values(db, scope, documents),
        taken=_taken(db, scope, documents),
        is_used=is_used,
        highest_used=highest_used,
        max_skips=max_skips,
    )
    return look, value


def preview(
    db: Session,
    *,
    scope: Scope,
    series_code: str,
    reference_date: date,
    proposed: SeriesConfiguration | None = None,
    default: SeriesConfiguration | None = None,
    documents: DocumentNumbers | None = None,
    is_used: Callable[[str], bool] | None = None,
    highest_used: HighestUsed | None = None,
    max_skips: int = MAX_SKIPS,
    starting: int | None = None,
) -> str:
    """What the next allocation for this date would give. Writes nothing.

    Reads the counter for the date's OWN period, so a preview for a backdated
    document shows that period's next number rather than the current one. Given
    what ``allocate`` is given, it finds the same number if nobody allocates in
    between. With ``default``, or ``documents.default``, it also answers for a
    series that has not been created yet. ``proposed`` answers for a format that is
    not saved, ``starting`` for a next value that is not set.
    """
    look, value = _preview_value(
        db,
        scope=scope,
        series_code=series_code,
        reference_date=reference_date,
        proposed=proposed,
        default=default,
        documents=documents,
        is_used=is_used,
        highest_used=highest_used,
        max_skips=max_skips,
        starting=starting,
    )
    return format_number(look, value=value, reference_date=reference_date)


def _used_values(
    db: Session, scope: Scope, documents: DocumentNumbers | None
) -> Callable[..., object] | None:
    if documents is None:
        return None
    return lambda query: documents.used_values(db, scope, query)


def _taken(
    db: Session, scope: Scope, documents: DocumentNumbers | None
) -> Callable[[Sequence[str]], Iterable[str]] | None:
    if documents is None or documents.taken is None:
        return None
    ask = documents.taken
    return lambda numbers: ask(db, scope, numbers)


def _series_or_default(
    db: Session,
    scope: Scope,
    series_code: str,
    documents: DocumentNumbers | None,
    default: SeriesConfiguration | None = None,
) -> SeriesRow:
    """The stored series, or an unsaved one of the declared default format."""
    if documents is not None and documents.series_code != series_code:
        raise _error(
            "wrong_documents",
            "The document declaration belongs to another series.",
            series_code=series_code,
        )
    series = _find_series(db, scope, series_code)
    if series is not None:
        return series
    if default is None and documents is not None:
        default = documents.default
    if default is None:
        return _require_series(db, scope, series_code)
    default.validate()
    series_model, *_ = _models(scope)
    unsaved = series_model(series_code=series_code)
    _write_configuration(unsaved, default)
    return unsaved


# ── Plane plumbing ──────────────────────────────────────────────────────────


def _models(scope: Scope) -> ModelSet:
    if isinstance(scope, TenantScope):
        return NumberSeries, SeriesCounter, AllocationReceipt, SeriesRepair
    if isinstance(scope, PlatformScope):
        return (
            PlatformNumberSeries,
            PlatformSeriesCounter,
            PlatformAllocationReceipt,
            PlatformSeriesRepair,
        )
    raise _error(
        "unknown_scope",
        "An explicit TenantScope or PlatformScope is required.",
        scope=type(scope).__name__,
    )


def _later_looks(db: Session, scope: Scope, series_code: str) -> list[FormatRow]:
    """The formats that followed the series' own, newest first. Withdrawn ones
    and the rows that withdrew them are left out."""
    model = SeriesFormat if isinstance(scope, TenantScope) else PlatformSeriesFormat
    stmt = (
        select(model)
        .where(model.series_code == series_code)
        .order_by(model.revision.desc())
    )
    rows = cast(list[FormatRow], list(db.scalars(_tenant_filter(stmt, scope, model))))
    withdrawn = {row.withdraws for row in rows}
    return [
        row for row in rows if row.withdraws is None and row.revision not in withdrawn
    ]


def _in_effect(
    db: Session,
    scope: Scope,
    series: SeriesRow | SeriesConfiguration,
    reference_date: date,
) -> tuple[SeriesRow | FormatRow | SeriesConfiguration, bool]:
    """How this date's numbers look, and whether the series ever had another
    format. Called with the series locked wherever a number is given out."""
    later = _later_looks(db, scope, series.series_code)
    for row in later:
        if row.effective_from is None or row.effective_from <= reference_date:
            return row, True
    return series, bool(later)


def _tenant_filter(stmt: Select[_Row], scope: Scope, model: Any) -> Select[_Row]:
    if isinstance(scope, TenantScope):
        return stmt.where(model.tenant_id == scope.tenant_id)
    return stmt


def _find_series(
    db: Session, scope: Scope, series_code: str, *, lock: bool = False
) -> SeriesRow | None:
    """The series row, optionally locked FOR UPDATE.

    LOCK ORDER IS SERIES, THEN PERIOD COUNTER — everywhere, without exception.
    Taking them in the other order anywhere would deadlock against every path
    that takes them in this one.
    """
    series_model, *_ = _models(scope)
    stmt = select(series_model).where(series_model.series_code == series_code)
    stmt = _tenant_filter(stmt, scope, series_model)
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    return cast(SeriesRow | None, db.execute(stmt).scalar_one_or_none())


def _require_series(
    db: Session, scope: Scope, series_code: str, *, lock: bool = False
) -> SeriesRow:
    series = _find_series(db, scope, series_code, lock=lock)
    if series is None:
        raise _error(
            "series_not_configured",
            "No configured series for this code. A series is configured "
            "explicitly through configure_series; this module never invents one.",
            series_code=series_code,
        )
    return series


def _find_counter(
    db: Session, scope: Scope, series_code: str, period_key: str
) -> CounterRow | None:
    _, counter_model, *_ = _models(scope)
    stmt = select(counter_model).where(
        counter_model.series_code == series_code,
        counter_model.period_key == period_key,
    )
    return cast(
        CounterRow | None,
        db.execute(_tenant_filter(stmt, scope, counter_model)).scalar_one_or_none(),
    )


def _locked_counter(
    db: Session,
    scope: Scope,
    series: SeriesRow | FormatRow | SeriesConfiguration,
    period_key: str,
) -> CounterRow:
    """The counter for this period, created if absent, then locked.

    `INSERT ... ON CONFLICT DO NOTHING` before `SELECT ... FOR UPDATE` is the
    one shape Sub genuinely contributes. ERP does query-then-insert, so two
    first allocations race on the unique constraint before either holds a lock.
    """
    _, counter_model, *_ = _models(scope)
    values: dict[str, object] = {
        "id": uuid4(),
        "series_code": series.series_code,
        "period_key": period_key,
        "next_value": series.start_value,
    }
    if isinstance(scope, TenantScope):
        values["tenant_id"] = scope.tenant_id
    db.execute(pg_insert(counter_model).values(**values).on_conflict_do_nothing())

    stmt = select(counter_model).where(
        counter_model.series_code == series.series_code,
        counter_model.period_key == period_key,
    )
    counter = db.execute(
        _tenant_filter(stmt, scope, counter_model)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one()
    return cast(CounterRow, counter)


def _past_restore(
    db: Session,
    scope: Scope,
    series_code: str,
    period_key: str,
    counter: CounterRow | None,
    next_value: int,
) -> PastRestore | None:
    """One answer for the allocation and the preview: the same number."""
    _, _, receipt_model, _ = _models(scope)

    def said_earlier(mark: str) -> int | None:
        kept = _find_counter(db, scope, series_code, EARLIER)
        if kept is None or kept.restored_for != mark:
            return None
        return int(kept.next_value) - 1

    return past_restore(
        db,
        scope=scope,
        series_code=series_code,
        period_key=period_key,
        next_value=next_value,
        restored_for=None if counter is None else counter.restored_for,
        receipt_model=receipt_model,
        every_period=NO_PERIOD,
        said_earlier=said_earlier,
    )


def _move_past_restore(
    db: Session,
    scope: Scope,
    counter: CounterRow,
    series_code: str,
    period_key: str,
    by: str | None,
) -> None:
    """Under the series lock, once per restore: the second of two waits and
    finds the mark."""
    previous = int(counter.next_value)
    moved = _past_restore(db, scope, series_code, period_key, counter, previous)
    if moved is None:
        return
    if moved.asks:
        raise _held(db, series_code)
    counter.next_value = moved.next_value
    counter.restored_for = moved.mark
    if moved.next_value > previous:
        _record_repair(
            db,
            scope=scope,
            series_code=series_code,
            period_key=period_key,
            previous=previous,
            new=moved.next_value,
            proven_minimum=moved.next_value - 1,
            reason=moved.reason,
            repaired_by=by or "numbering",
        )


# ── Allocation ──────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class Allocation:
    """One allocated number and the period it belongs to."""

    formatted_number: str
    value: int
    series_code: str
    period_key: str
    reference_date: date
    replayed: bool


def allocate(
    db: Session,
    *,
    scope: Scope,
    series_code: str,
    reference_date: date,
    idempotency_key: str,
    allocated_by: str | None = None,
    partition_key: str | None = None,
    document_reference: str | None = None,
    is_used: Callable[[str], bool] | None = None,
    highest_used: HighestUsed | None = None,
    max_skips: int = MAX_SKIPS,
    documents: DocumentNumbers | None = None,
) -> Allocation:
    """Allocate atomically with a claim for an enrolled immutable series.

    Legacy calls retain their a3 fingerprint, including replay after enrollment.
    A fresh enrolled operation must supply document identity; kernel replay of
    an old allocation returns before that first-execution requirement.

    For numbers that reached documents without passing through here:

    * ``documents`` (the application's ``DocumentNumbers``) is asked which
      values of the period are used, in portions, and the first gap is taken, so
      a used block of any size is passed and one high number causes no jump.
    * ``is_used(formatted_number)`` says whether a document already carries the
      number. It is asked in this transaction, with the series locked, and the
      allocation moves on until a number is free, asking at most ``max_skips``
      times more before ``numbering.too_many_used_numbers``.
    * ``highest_used`` is the highest value already used in the period; the
      counter goes past it in one step. An int is applied as given. A function
      of the period key is asked only once ``is_used`` has found a used number
      (every time when there is no ``is_used``).

    Numbers passed over are recorded as a series repair. An error changes
    nothing, and a replay returns the number first given without asking again.
    """
    try:
        return _allocate(
            db,
            scope=scope,
            series_code=series_code,
            reference_date=reference_date,
            idempotency_key=idempotency_key,
            allocated_by=allocated_by,
            partition_key=partition_key,
            document_reference=document_reference,
            is_used=is_used,
            highest_used=highest_used,
            max_skips=max_skips,
            documents=documents,
        )
    except IntegrityError as exc:
        constraint = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
        if constraint in (
            "uq_number_claims_rendered",
            "uq_number_claims_document",
            "uq_platform_number_claims_rendered",
            "uq_platform_number_claims_document",
        ):
            from dotmac_numbering.replacement import NumberCollision

            raise NumberCollision() from exc
        raise


def _allocate(
    db: Session,
    *,
    scope: Scope,
    series_code: str,
    reference_date: date,
    idempotency_key: str,
    allocated_by: str | None = None,
    partition_key: str | None = None,
    document_reference: str | None = None,
    is_used: Callable[[str], bool] | None = None,
    highest_used: HighestUsed | None = None,
    max_skips: int = MAX_SKIPS,
    documents: DocumentNumbers | None = None,
) -> Allocation:
    """Reserve the next value of a configured series for its period.

    At-most-once is delegated to `dotmac_kernel.idempotency`, which owns the
    replay, the fingerprint conflict and the concurrent-key race.
    """
    if documents is not None and documents.series_code != series_code:
        raise _error(
            "wrong_documents",
            "The document declaration belongs to another series.",
            series_code=series_code,
        )
    if not series_code:
        raise _error("missing_series_code", "A series code is required.")
    if not idempotency_key:
        raise _error(
            "missing_idempotency_key", "An allocation requires an idempotency identity."
        )
    if max_skips < 0:
        raise _error(
            "invalid_max_skips",
            "max_skips cannot be negative.",
            max_skips=max_skips,
        )
    if not isinstance(reference_date, date) or isinstance(reference_date, datetime):
        raise _error(
            "invalid_reference_date",
            "reference_date must be a date and must be supplied explicitly: "
            "this module reads no clock.",
        )

    # Imported here, not at module scope: `dotmac_kernel.idempotency` pulls
    # `dotmac_kernel.db`, which builds an engine on import, and this package
    # must import without a DATABASE_URL (a wheel is inspected before any
    # deployment configures one).
    from dotmac_kernel.idempotency import (
        execute_once,
        execute_once_platform,
        fingerprint_of,
    )

    fingerprint_inputs: dict[str, object] = {
        "series_code": series_code,
        "reference_date": reference_date.isoformat(),
    }
    if partition_key is not None or document_reference is not None:
        from dotmac_numbering.replacement import read_series

        domain = read_series(db, scope=scope, series_code=series_code).domain
        if domain is None:
            raise _error(
                "series_not_enrolled", "Claim arguments require an enrolled series."
            )
        fingerprint_inputs.update(
            domain_code=domain.code,
            partition_key=domain.partition_key(partition_key),
            document_reference=document_reference,
        )
    fingerprint = fingerprint_of(fingerprint_inputs)

    def operation(session: Session) -> dict[str, object]:
        return _do_allocate(
            session,
            scope=scope,
            series_code=series_code,
            reference_date=reference_date,
            idempotency_key=idempotency_key,
            allocated_by=allocated_by,
            partition_key=partition_key,
            document_reference=document_reference,
            is_used=is_used,
            highest_used=highest_used,
            max_skips=max_skips,
            documents=documents,
        )

    if isinstance(scope, TenantScope):
        outcome = execute_once(
            db,
            tenant_id=scope.tenant_id,
            scope=ALLOCATE_SCOPE,
            key=idempotency_key,
            operation=operation,
            operation_name=f"{ALLOCATE_SCOPE}:{series_code}",
            fingerprint=fingerprint,
        )
    else:
        _models(scope)  # refuse an unknown scope before spending a key
        outcome = execute_once_platform(
            db,
            scope=ALLOCATE_SCOPE,
            key=idempotency_key,
            operation=operation,
            operation_name=f"{ALLOCATE_SCOPE}:{series_code}",
            fingerprint=fingerprint,
        )

    result = outcome.result
    formatted_number = result["formatted_number"]
    value = result["value"]
    period_key = result["period_key"]
    result_reference_date = result["reference_date"]
    if (
        not isinstance(formatted_number, str)
        or not isinstance(value, int)
        or isinstance(value, bool)
        or not isinstance(period_key, str)
        or not isinstance(result_reference_date, str)
    ):
        raise _error(
            "invalid_allocation_result",
            "The idempotency ledger returned an invalid allocation result.",
        )
    return Allocation(
        formatted_number=formatted_number,
        value=value,
        series_code=series_code,
        period_key=period_key,
        reference_date=date.fromisoformat(result_reference_date),
        replayed=outcome.replayed,
    )


def _do_allocate(
    db: Session,
    *,
    scope: Scope,
    series_code: str,
    reference_date: date,
    idempotency_key: str,
    allocated_by: str | None,
    partition_key: str | None = None,
    document_reference: str | None = None,
    is_used: Callable[[str], bool] | None = None,
    highest_used: HighestUsed | None = None,
    max_skips: int = MAX_SKIPS,
    documents: DocumentNumbers | None = None,
) -> dict[str, object]:
    # Series first, then the period counter. Without the series lock a first
    # allocation can read old configuration while a concurrent
    # `configure_series` commits new values, and the number is then formatted
    # from a configuration that no longer exists.
    series = _require_series(db, scope, series_code, lock=True)
    look, changed = _in_effect(db, scope, series, reference_date)
    period_key = period_for(reference_date, look.reset_policy)
    counter = _locked_counter(db, scope, look, period_key)
    _move_past_restore(db, scope, counter, series_code, period_key, allocated_by)

    first = int(counter.next_value)
    value, used, highest, passed, given = _next_free(
        db,
        scope,
        look,
        changed=changed,
        period_key=period_key,
        reference_date=reference_date,
        first=first,
        used_values=_used_values(db, scope, documents),
        taken=_taken(db, scope, documents),
        is_used=is_used,
        highest_used=highest_used,
        max_skips=max_skips,
    )
    formatted = format_number(look, value=value, reference_date=reference_date)
    if value > first:
        reason = f"skipped {value - first} number(s), values {first} to {value - 1}"
        if highest is not None:
            reason += f"; highest value in use given as {highest}"
        if passed:
            reason += f"; {passed + len(used)} already on documents"
        elif used:
            reason += f"; already on documents: {used[0]} to {used[-1]} ({len(used)})"
        if given:
            reason += f"; {given} given out before in an earlier format"
        _record_repair(
            db,
            scope=scope,
            series_code=series_code,
            period_key=period_key,
            previous=first,
            new=value,
            proven_minimum=value - 1,
            reason=reason,
            repaired_by=allocated_by or "numbering",
        )

    from dotmac_numbering.replacement import _allocation_claim

    _allocation_claim(
        db,
        scope=scope,
        series=series,
        formatted_number=formatted,
        partition_key=partition_key,
        document_reference=document_reference,
        idempotency_key=idempotency_key,
    )
    counter.next_value = value + 1

    _, _, receipt_model, _ = _models(scope)
    receipt = receipt_model(
        series_code=series_code,
        period_key=period_key,
        allocated_value=value,
        formatted_number=formatted,
        reference_date=reference_date,
        idempotency_key=idempotency_key,
        # `allocated_at` is a server default. Transaction time records
        # evidence; it never influences the period, the format or the value.
        allocated_by=allocated_by,
    )
    if isinstance(scope, TenantScope):
        cast(AllocationReceipt, receipt).tenant_id = scope.tenant_id
    db.add(receipt)
    db.flush()

    return {
        "formatted_number": formatted,
        "value": value,
        "period_key": period_key,
        "reference_date": reference_date.isoformat(),
    }


def _next_free(
    db: Session,
    scope: Scope,
    look: SeriesRow | FormatRow | SeriesConfiguration,
    *,
    changed: bool,
    period_key: str,
    reference_date: date,
    first: int,
    **search: Any,
) -> tuple[int, list[str], int | None, int, int]:
    """`_free_value`, and never a number this series gave out before.

    With one format the counter alone sees to that. Two formats can write the
    same text for different values, also when an old one comes back. The last
    number of the answer counts the values passed for that reason.
    """
    value, used, highest, passed = _free_value(
        look,
        period_key=period_key,
        reference_date=reference_date,
        first=first,
        **search,
    )
    given = 0
    if not changed:
        return value, used, highest, passed, given
    search["highest_used"] = None
    while (free := _not_given(db, scope, look, value, reference_date)) != value:
        given += free - value
        value, more, _, by_documents = _free_value(
            look,
            period_key=period_key,
            reference_date=reference_date,
            first=free,
            **search,
        )
        used += more
        passed += by_documents
    return value, used, highest, passed, given


def _not_given(
    db: Session, scope: Scope, look: Any, value: int, reference_date: date
) -> int:
    """The first value from ``value`` whose text no receipt of the series has."""
    _, _, receipt_model, _ = _models(scope)
    while True:
        texts = {
            format_number(look, value=item, reference_date=reference_date): item
            for item in range(value, value + 100)
        }
        stmt = select(receipt_model.formatted_number).where(
            receipt_model.series_code == look.series_code,
            receipt_model.formatted_number.in_(texts),
        )
        given = set(db.scalars(_tenant_filter(stmt, scope, receipt_model)))
        for text, item in texts.items():
            if text not in given:
                return item
        value += 100


def _free_value(
    series: SeriesRow | FormatRow | SeriesConfiguration,
    *,
    period_key: str,
    reference_date: date,
    first: int,
    used_values: Callable[..., Any] | None,
    is_used: Callable[[str], bool] | None,
    highest_used: HighestUsed | None,
    max_skips: int,
    taken: Callable[[Sequence[str]], Iterable[str]] | None = None,
) -> tuple[int, list[str], int | None, int]:
    """The first value from ``first`` that may be issued.

    Also the used numbers ``is_used`` named on the way, the highest value that
    was given, and how many values the document declaration reported as used.
    """
    passed = 0
    value = first
    highest: int | None = None
    used: list[str] = []
    pending = highest_used
    if isinstance(pending, int):
        highest = _highest(pending)
        value = max(value, highest + 1)
        pending = None
    elif pending is not None and is_used is None:
        found = pending(period_key)
        if found is not None:
            highest = _highest(found)
            value = max(value, highest + 1)
        pending = None

    def ask(start: int) -> list[int]:
        query = used_query(
            series,
            period_key=period_key,
            reference_date=reference_date,
            start=start,
            limit=PORTION,
        )
        assert used_values is not None
        return _checked_answer(series.series_code, query, used_values(query))

    def next_free(start: int) -> int:
        """The first value from ``start`` that no document carries."""
        if taken is not None and _shows_only_what_restarts(series):
            return _first_untaken(
                taken, series, reference_date, start, series_code=series.series_code
            )
        return first_free(ask, start)

    asked = 0
    while True:
        # Asking the documents costs a search of them, with the series locked:
        # with ``is_used`` too, only once it has found the value taken.
        if used_values is not None and is_used is None:
            free = next_free(value)
            passed += free - value
            value = free
        if value >= MAX_VALUE:
            raise _error(
                "series_exhausted",
                "This series has reached the maximum supported value for the "
                "period.",
                series_code=series.series_code,
                period_key=period_key,
            )
        if is_used is None:
            break
        formatted = format_number(series, value=value, reference_date=reference_date)
        if not is_used(formatted):
            break
        if pending is not None:
            found = pending(period_key)
            pending = None
            if found is not None:
                highest = _highest(found)
                if highest + 1 > value:
                    used.append(formatted)
                    value = highest + 1
                    continue
        if used_values is not None:
            free = next_free(value)
            if free > value:
                passed += free - value
                value = free
                continue
        used.append(formatted)
        if asked >= max_skips:
            raise _error(
                "too_many_used_numbers",
                f"{len(used)} numbers in a row are already in use, the last "
                f"{formatted}. Nothing was allocated. Give highest_used, or "
                "advance the counter with advance_to_at_least.",
                series_code=series.series_code,
                period_key=period_key,
                last_tried=formatted,
            )
        asked += 1
        value += 1
    return value, used, highest, passed


def _shows_only_what_restarts(series: Any) -> bool:
    """Whether the counter's own period fixes every year and month written."""
    if series.include_month:
        return bool(series.reset_policy == "monthly")
    return not series.include_year or series.reset_policy != "never"


#: Values in the first round asked by text; each further round asks ten times
#: as many, up to ``PORTION``.
_FIRST_ROUND: Final[int] = 10


def _first_untaken(
    taken: Callable[[Sequence[str]], Iterable[str]],
    series: Any,
    reference_date: date,
    value: int,
    *,
    series_code: str,
) -> int:
    """The first value from ``value`` that no document carries in any width."""
    widest = max(series.min_digits, MAX_VALUE_DIGITS)
    size = _FIRST_ROUND
    while True:
        values = range(value, value + size)
        texts = {
            _written(series, item, reference_date, digits): item
            for item in values
            for digits in range(max(series.min_digits, len(str(item))), widest + 1)
        }
        if not texts:
            return value
        found: set[int] = set()
        for number in taken(list(texts)):
            if number not in texts:
                raise _error(
                    "unusable_document_answer",
                    "The application's taken numbers must be among those asked "
                    "for, spelled the same. Nothing was allocated.",
                    series_code=series_code,
                )
            found.add(texts[number])
        for item in values:
            if item not in found:
                return item
        value += size
        size = min(size * 10, PORTION)


def _checked_answer(series_code: str, query: Any, answer: Any) -> list[int]:
    """The application's used values, refused if they are not what was asked:
    a wrong portion would have a used number issued without a word."""
    values = list(answer)
    previous = query.start - 1
    for value in values:
        if value <= previous or len(values) > query.limit:
            raise _error(
                "unusable_document_answer",
                "The application's used values must be distinct, ascending, from "
                "the start asked for and no more than the limit. Nothing was "
                "allocated.",
                series_code=series_code,
                period_key=query.period_key,
            )
        previous = value
    return values


def _highest(value: int) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise _error(
            "invalid_highest_used",
            "highest_used must be a whole number, zero or more.",
            highest_used=value,
        )
    return value


# ── Repair ──────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class Repair:
    """The outcome of one repair, and the evidence row that records it."""

    series_code: str
    period_key: str
    previous_next_value: int
    new_next_value: int
    changed: bool


def advance_to_at_least(
    db: Session,
    *,
    scope: Scope,
    series_code: str,
    period_key: str,
    proven_minimum: int,
    reason: str,
    repaired_by: str,
    repaired_by_name: str | None = None,
) -> Repair:
    """Move ONE period's counter forward to caller-proven evidence.

    Advance-only by construction, and it names the period it repairs: a series
    has one counter per period, so a repair that could not say which one would
    be guessing.

    Every attempt that changes a counter writes immutable evidence. A repair
    moves a number that will be printed on a document; doing it without a
    durable record of who, why and from what is how the sources lost the
    ability to explain their own sequences. ``repaired_by_name`` marks a move a
    person made on the page.
    """
    if proven_minimum < 1 or proven_minimum >= MAX_VALUE:
        raise _error(
            "invalid_proven_minimum",
            "Repair evidence must be positive and below the maximum.",
            proven_minimum=proven_minimum,
        )
    if not reason:
        raise _error("missing_reason", "A repair must state why it was made.")
    if not repaired_by:
        raise _error("missing_actor", "A repair must name an accountable actor.")

    series = _require_series(db, scope, series_code, lock=True)
    looks = [*_later_looks(db, scope, series_code), series]
    look = next(
        (one for one in looks if _is_period_key(period_key, one.reset_policy)), None
    )
    if look is None:
        raise _error(
            "invalid_period_key",
            "The period key does not match the series reset policy.",
            period_key=period_key,
            reset_policy=looks[0].reset_policy,
        )
    counter = _locked_counter(db, scope, look, period_key)

    previous = int(counter.next_value)
    target = proven_minimum + 1
    changed = target > previous
    if changed:
        counter.next_value = target

    _record_repair(
        db,
        scope=scope,
        series_code=series_code,
        period_key=period_key,
        previous=previous,
        new=int(counter.next_value),
        proven_minimum=proven_minimum,
        reason=reason,
        repaired_by=repaired_by,
        repaired_by_name=repaired_by_name,
    )

    return Repair(
        series_code=series_code,
        period_key=period_key,
        previous_next_value=previous,
        new_next_value=int(counter.next_value),
        changed=changed,
    )


def _record_repair(
    db: Session,
    *,
    scope: Scope,
    series_code: str,
    period_key: str,
    previous: int,
    new: int,
    proven_minimum: int,
    reason: str,
    repaired_by: str,
    repaired_by_name: str | None = None,
) -> None:
    _, _, _, repair_model = _models(scope)
    evidence = repair_model(
        series_code=series_code,
        period_key=period_key,
        previous_next_value=previous,
        new_next_value=new,
        proven_minimum=proven_minimum,
        reason=reason,
        repaired_by=repaired_by,
        repaired_by_name=repaired_by_name,
    )
    if isinstance(scope, TenantScope):
        cast(SeriesRepair, evidence).tenant_id = scope.tenant_id
    db.add(evidence)
    db.flush()


def _is_period_key(period_key: str, reset_policy: str) -> bool:
    """A malformed period key would create a counter nothing ever reads."""
    if reset_policy == "never":
        return period_key == NO_PERIOD
    if reset_policy == "yearly":
        return len(period_key) == 4 and period_key.isdigit()
    return (
        len(period_key) == 7
        and period_key[4] == "-"
        and period_key[:4].isdigit()
        and period_key[5:].isdigit()
        and 1 <= int(period_key[5:]) <= 12
    )


__all__ = [
    "ALLOCATE_SCOPE",
    "MAX_DIGITS",
    "MAX_SKIPS",
    "MAX_VALUE",
    "Allocation",
    "HighestUsed",
    "NumberingError",
    "Repair",
    "SeriesConfiguration",
    "advance_to_at_least",
    "allocate",
    "configure_series",
    "ensure_series",
    "format_number",
    "period_for",
    "preview",
]
