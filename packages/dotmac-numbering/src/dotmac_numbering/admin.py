"""What the series page reads and changes, on either plane.

Nothing here allocates, and nothing here rewrites a number already given: a
format change goes through ``change_format`` and a next-number change through
``advance_to_at_least``, which only moves forward.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime
from typing import Any, Final, TypeVar, cast

from dotmac_kernel.app_keys import last_restore
from dotmac_kernel.cache import Scope
from sqlalchemy import func, literal, select, union_all
from sqlalchemy.orm import Session

from dotmac_numbering.declared import DeclaredSeries, declared_series
from dotmac_numbering.formats import (
    FormatChange,
    _model,
    change_format,
    configuration_of,
    format_changes,
    hold_series,
    planned_format,
    series_version,
    withdraw_format,
)
from dotmac_numbering.models import NO_PERIOD
from dotmac_numbering.restore import EARLIER, _day_of, asked_periods, given_lately
from dotmac_numbering.service import (
    MAX_VALUE,
    NumberingError,
    Repair,
    SeriesConfiguration,
    SeriesRow,
    _find_counter,
    _find_series,
    _in_effect,
    _is_period_key,
    _later_looks,
    _locked_counter,
    _models,
    _past_restore,
    _preview_value,
    _record_repair,
    _require_series,
    _tenant_filter,
    advance_to_at_least,
    ensure_series,
    format_number,
    period_for,
)

_Done = TypeVar("_Done")


@dataclass(frozen=True, slots=True)
class SeriesView:
    """One series as the page shows it on a given date."""

    code: str
    name: str
    configuration: SeriesConfiguration
    period_key: str
    next_value: int
    next_number: str | None
    last_used: datetime | None
    fixed: bool
    planned: tuple[date, SeriesConfiguration] | None
    version: str


@dataclass(frozen=True, slots=True)
class HistoryEntry:
    """A move of a counter or a change of the format, newest first."""

    at: datetime
    by: str
    repair: Any | None = None
    change: FormatChange | None = None


def _name(code: str, declared: DeclaredSeries | None) -> str:
    return declared.name if declared is not None else code


def _stored(db: Session, scope: Scope) -> dict[str, SeriesRow]:
    series_model, *_ = _models(scope)
    rows = db.scalars(_tenant_filter(select(series_model), scope, series_model))
    return {row.series_code: row for row in cast(Iterable[SeriesRow], rows)}


def all_series(db: Session, *, scope: Scope) -> list[tuple[str, str]]:
    """(code, name) of every series, declared or stored."""
    declared = declared_series(db, scope)
    return [
        (code, _name(code, declared.get(code)))
        for code in {**declared, **_stored(db, scope)}
    ]


def find_series(
    db: Session, *, scope: Scope, wanted: str, on: date
) -> list[tuple[str, str]]:
    """(code, name) of the series with this text in the name, the code or the next
    number as it shows, which starts with the prefix."""
    every = all_series(db, scope=scope)
    text = wanted.strip().casefold()
    if not text:
        return every
    declared = declared_series(db, scope)

    def shows(code: str) -> bool:
        view = _view(db, scope, code, on, declared.get(code))
        planned = view.planned[1].prefix if view.planned else ""
        return any(
            text in shown.casefold()
            for shown in (view.next_number or "", view.configuration.prefix, planned)
        )

    return [
        one
        for one in every
        if text in one[1].casefold() or text in one[0].casefold() or shows(one[0])
    ]


def counters(db: Session, *, scope: Scope, series_code: str) -> dict[str, int]:
    """Next value per period that has a counter."""
    _, counter_model, *_ = _models(scope)
    stmt = select(counter_model.period_key, counter_model.next_value).where(
        counter_model.series_code == series_code
    )
    return {
        period: int(value)
        for period, value in db.execute(_tenant_filter(stmt, scope, counter_model))
    }


def _last_used(db: Session, scope: Scope, series_code: str) -> datetime | None:
    _, _, receipt_model, _ = _models(scope)
    stmt = select(func.max(receipt_model.allocated_at)).where(
        receipt_model.series_code == series_code
    )
    return db.execute(_tenant_filter(stmt, scope, receipt_model)).scalar_one()


def _next(
    db: Session,
    scope: Scope,
    code: str,
    on: date,
    declared: DeclaredSeries | None,
    proposed: SeriesConfiguration | None = None,
    starting: int | None = None,
) -> str:
    """The number ``allocate`` would give a document of this date: the same
    search, among the same documents."""
    return _found(db, scope, code, on, declared, proposed, starting)[1]


def _found(
    db: Session,
    scope: Scope,
    code: str,
    on: date,
    declared: DeclaredSeries | None,
    proposed: SeriesConfiguration | None = None,
    starting: int | None = None,
) -> tuple[int, str]:
    search: dict[str, Any] = {}
    if declared is not None:
        search = {"default": declared.default, **declared.search()}
    look, value = _preview_value(
        db,
        scope=scope,
        series_code=code,
        reference_date=on,
        proposed=proposed,
        starting=starting,
        **search,
    )
    return value, format_number(look, value=value, reference_date=on)


def _above(current: int) -> NumberingError:
    return NumberingError("not_upwards", f"Enter {current + 1} or higher.")


def _too_high() -> NumberingError:
    return NumberingError("not_upwards", "Enter a lower number.")


def _current(db: Session, scope: Scope, view: SeriesView, period_key: str) -> int:
    return counters(db, scope=scope, series_code=view.code).get(
        period_key, view.configuration.start_value
    )


def is_period(period_key: str, reset_policy: str) -> bool:
    """Whether a counter of this key belongs to that reset policy."""
    return _is_period_key(period_key, reset_policy) and not period_key.startswith(
        "0000"
    )


def _day_in(period_key: str, on: date) -> date:
    """A day of that period: ``on`` itself when it lies in it."""
    if period_key in (NO_PERIOD, f"{on:%Y}", f"{on:%Y-%m}"):
        return on
    year, _, month = period_key.partition("-")
    return date(int(year), int(month or 1), 1)


def advanced_number(
    db: Session,
    *,
    scope: Scope,
    view: SeriesView,
    period_key: str,
    next_value: int | None,
    on: date,
) -> tuple[str, str | None, int]:
    """A period's next number now, after a move to ``next_value``, and how many
    numbers lie between the two as shown. Writes nothing, and refuses what the move
    itself would refuse."""
    if not is_period(period_key, view.configuration.reset_policy):
        raise NumberingError("unknown_period", "Choose a period.")
    day = _day_in(period_key, on)
    declared = declared_series(db, scope).get(view.code)
    now_value, now = _found(db, scope, view.code, day, declared)
    if next_value is None:
        return now, None, 0
    if next_value >= MAX_VALUE:
        raise _too_high()
    current = _current(db, scope, view, period_key)
    if next_value <= current:
        raise _above(current)
    new_value, new = _found(db, scope, view.code, day, declared, starting=next_value)
    # Numbers already on documents are passed over either way.
    return now, new, new_value - now_value


def next_number(
    db: Session,
    *,
    scope: Scope,
    series_code: str,
    on: date,
    proposed: SeriesConfiguration | None = None,
    starting: int | None = None,
) -> str:
    """The next number for this date, in ``proposed`` or from ``starting`` if
    given. Writes nothing."""
    declared = declared_series(db, scope).get(series_code)
    return _next(db, scope, series_code, on, declared, proposed, starting)


def _view(
    db: Session, scope: Scope, code: str, on: date, declared: DeclaredSeries | None
) -> SeriesView:
    series = _find_series(db, scope, code)
    if series is not None:
        look, _ = _in_effect(db, scope, series, on)
    elif declared is not None:
        look = declared.default
    else:
        _require_series(db, scope, code)
        raise AssertionError("unreachable")
    configuration = configuration_of(look)
    period = period_for(on, configuration.reset_policy)
    try:
        number: str | None = _next(db, scope, code, on, declared)
    except NumberingError:
        number = None  # the page stays open: a next number can be set on it
    return SeriesView(
        code=code,
        name=_name(code, declared),
        configuration=configuration,
        period_key=period,
        next_value=counters(db, scope=scope, series_code=code).get(
            period, configuration.start_value
        ),
        next_number=number,
        last_used=_last_used(db, scope, code),
        fixed=series is not None and bool(series.strict_identity),
        planned=planned_format(db, scope=scope, series_code=code, on=on),
        version=series_version(db, scope=scope, series_code=code),
    )


def series_view(db: Session, *, scope: Scope, series_code: str, on: date) -> SeriesView:
    return _view(
        db, scope, series_code, on, declared_series(db, scope).get(series_code)
    )


def series_views(
    db: Session, *, scope: Scope, codes: list[str], on: date
) -> list[SeriesView]:
    """These series in this order: one page of the list."""
    declared = declared_series(db, scope)
    return [_view(db, scope, code, on, declared.get(code)) for code in codes]


def history(
    db: Session,
    *,
    scope: Scope,
    series_code: str,
    page_of: Callable[[int], tuple[int, int]],
) -> tuple[list[HistoryEntry], int]:
    """One page of everything that happened to a series, and how much there is.

    ``page_of`` is told how much there is and answers with offset and limit.
    Moves of a counter include the numbers an allocation passed over.
    """
    if _find_series(db, scope, series_code) is None:
        page_of(0)
        return [], 0
    *_, repair_model = _models(scope)
    format_model = _model(scope)
    both = union_all(
        _tenant_filter(
            select(
                repair_model.id, repair_model.repaired_at.label("at"), literal(0)
            ).where(repair_model.series_code == series_code),
            scope,
            repair_model,
        ),
        _tenant_filter(
            select(
                format_model.id,
                format_model.changed_at.label("at"),
                format_model.revision,
            ).where(format_model.series_code == series_code),
            scope,
            format_model,
        ),
    ).subquery()
    key, at, revision = both.c
    total = db.execute(select(func.count()).select_from(both)).scalar_one()
    offset, limit = page_of(int(total))
    page = db.execute(
        select(key, revision)
        .order_by(at.desc(), revision.desc(), key)
        .offset(offset)
        .limit(limit)
    ).all()
    moves = select(repair_model).where(
        repair_model.id.in_([key for key, number in page if not number])
    )
    moved: dict[Any, Any] = {
        row.id: row
        for row in cast(
            Iterable[Any], db.scalars(_tenant_filter(moves, scope, repair_model))
        )
    }
    changed = {
        change.revision: change
        for change in format_changes(db, scope=scope, series_code=series_code)
    }
    entries = []
    for key, number in page:
        if number:
            change = changed[number]
            entries.append(
                HistoryEntry(change.changed_at, change.changed_by_name, change=change)
            )
        else:
            row = moved[key]
            entries.append(
                HistoryEntry(
                    row.repaired_at, row.repaired_by_name or row.repaired_by, repair=row
                )
            )
    return entries, int(total)


def _on_series(
    db: Session, scope: Scope, series_code: str, act: Callable[[], _Done]
) -> _Done:
    """Act on a series that may only be declared yet: it is created with it, and
    not at all when the action is refused."""
    with db.begin_nested():
        declared = declared_series(db, scope).get(series_code)
        if declared is not None:
            ensure_series(db, scope=scope, configuration=declared.default)
        return act()


def set_format(
    db: Session,
    *,
    scope: Scope,
    configuration: SeriesConfiguration,
    on: date,
    effective_from: date | None,
    seen: str,
    actor: str,
    actor_name: str,
) -> tuple[SeriesConfiguration, SeriesConfiguration]:
    def act() -> tuple[SeriesConfiguration, SeriesConfiguration]:
        _refuse_from_before(db, scope, configuration, effective_from or on)
        return change_format(
            db,
            scope=scope,
            configuration=configuration,
            on=on,
            effective_from=effective_from,
            seen=seen,
            changed_by=actor,
            changed_by_name=actor_name,
        )

    return _on_series(db, scope, configuration.series_code, act)


#: As the history says that nobody knew the last number given.
_NOBODY: Final = "nobody can say"


def _refuse_from_before(
    db: Session, scope: Scope, configuration: SeriesConfiguration, on: date
) -> None:
    """Where nobody could say the last number, an earlier prefix may still have
    numbers on paper that nothing here knows (D-1938)."""
    code = configuration.series_code
    *_, repair_model = _models(scope)
    stmt = select(repair_model.id).where(
        repair_model.series_code == code,
        repair_model.reason.startswith(f"after a restore: {_NOBODY}"),
    )
    if db.execute(_tenant_filter(stmt, scope, repair_model).limit(1)).first() is None:
        return
    series = _require_series(db, scope, code)
    look, _ = _in_effect(db, scope, series, on)
    earlier = {one.prefix for one in (series, *_later_looks(db, scope, code))}
    if configuration.prefix != look.prefix and configuration.prefix in earlier:
        raise NumberingError(
            "prefix_used",
            "That prefix may have been used before the restore: type another",
            field="prefix",
        )


def withdraw_planned(
    db: Session,
    *,
    scope: Scope,
    series_code: str,
    on: date,
    seen: str,
    actor: str,
    actor_name: str,
) -> tuple[SeriesConfiguration, SeriesConfiguration]:
    with db.begin_nested():
        return withdraw_format(
            db,
            scope=scope,
            series_code=series_code,
            on=on,
            seen=seen,
            changed_by=actor,
            changed_by_name=actor_name,
        )


# -- after a restore (D-1902) -------------------------------------------------

#: The three answers. There is no default: a person says one.
NOT_ABOVE: Final = "not_above"
LAST_GIVEN: Final = "last_given"
NEW_PREFIX: Final = "new_prefix"


@dataclass(frozen=True, slots=True)
class AskedPeriod:
    """A period that waits for the answer."""

    period_key: str
    #: The highest number known to be given out, if any.
    known: int | None
    #: Given by the series in the 31 days before the pause.
    given_lately: int
    #: The next number the counter would take if the proposal is accepted.
    proposed: int
    #: The period after the pause's: only a document dated ahead had a number.
    later: bool


def asked_after_restore(
    db: Session, *, scope: Scope, series_code: str
) -> list[AskedPeriod]:
    """The periods of this series that give no number yet; empty where nothing
    waits. Writes nothing."""
    found = last_restore(db)
    if found is None:
        return []
    series = _find_series(db, scope, series_code)
    declared = declared_series(db, scope).get(series_code)
    if series is None and declared is None:
        return []
    *_, receipt_model, _ = _models(scope)
    day = _day_of(db, scope, found.restored_until)
    given: int | None = None
    # every format a document can still be numbered in: a restart planned for
    # a later day makes periods the pause's own format never asks of
    if series is None:
        assert declared is not None
        looks: list[Any] = [declared.default]
    else:
        looks = _looks_used(db, scope, series, day)
    for look in looks:
        keys = (
            (NO_PERIOD,)
            if look.reset_policy == "never"
            else asked_periods(day, look.reset_policy)
        )
        asked: list[AskedPeriod] = []
        for key in keys:
            counter = _find_counter(db, scope, series_code, key)
            first = int(counter.next_value if counter is not None else look.start_value)
            moved = _past_restore(db, scope, series_code, key, counter, first)
            if moved is None or not moved.asks:
                continue
            if given is None:
                given = given_lately(
                    db,
                    scope=scope,
                    series_code=series_code,
                    receipt_model=receipt_model,
                    until=found.restored_until,
                )[1]
            asked.append(
                AskedPeriod(key, moved.known, given, moved.next_value, moved.later)
            )
        if asked:
            return asked
    return []


def _looks_used(db: Session, scope: Scope, series: Any, day: date) -> list[Any]:
    """The format of ``day`` first, then every other one still to come."""
    first, _ = _in_effect(db, scope, series, day)
    looks: list[Any] = []
    for row in _later_looks(db, scope, series.series_code):
        looks.append(row)
        if row.effective_from is None:  # it hides every older one
            break
    else:
        looks.append(series)
    return [first, *(look for look in looks if look is not first)]


def answer_after_restore(
    db: Session,
    *,
    scope: Scope,
    series_code: str,
    answer: str,
    said: Mapping[str, int],
    prefix: str,
    on: date,
    seen: str,
    actor: str,
    actor_name: str,
) -> list[tuple[str, int, int]]:
    """The one answer of a person about a series after a restore. Returns
    (period, next number before, next number now) for every period answered.

    ``said`` is the last number given per period, for ``LAST_GIVEN``; under
    ``EARLIER`` the highest of all the earlier periods (D-1966). A counter
    never goes below the proposal, so an answer only leaves more free."""
    if answer not in (NOT_ABOVE, LAST_GIVEN, NEW_PREFIX):
        raise NumberingError("no_answer", "Choose an answer.", field="answer")

    def act() -> list[tuple[str, int, int]]:
        series = hold_series(db, scope=scope, series_code=series_code, seen=seen)
        found = last_restore(db)
        asked = asked_after_restore(db, scope=scope, series_code=series_code)
        if found is None or not asked:
            raise NumberingError("nothing_to_answer", "Nothing waits for an answer.")
        _check_said(answer, said, asked)
        how = "the proposal is accepted"
        if answer == NEW_PREFIX:
            _new_prefix(db, scope, series, prefix, on, actor, actor_name)
            how = f"{_NOBODY} the last number: new prefix {prefix}"
        look, _ = _in_effect(
            db, scope, series, _day_of(db, scope, found.restored_until)
        )
        done = []
        for period in asked:
            counter = _locked_counter(db, scope, look, period.period_key)
            previous = int(counter.next_value)
            # under a new prefix no number can collide
            target = previous if answer == NEW_PREFIX else period.proposed
            last = said.get(period.period_key) if answer == LAST_GIVEN else None
            if last is not None:
                target = max(target, last + 1)
                how = f"{last} was said to be the last number given"
            elif answer == LAST_GIVEN:
                how = "the proposal stands"
            if target >= MAX_VALUE:
                raise _too_high()
            counter.next_value = target
            counter.restored_for = found.mark
            _record_repair(
                db,
                scope=scope,
                series_code=series_code,
                period_key=period.period_key,
                previous=previous,
                new=target,
                proven_minimum=target - 1,
                reason=f"after a restore: {how}",
                repaired_by=actor,
                repaired_by_name=actor_name,
            )
            done.append((period.period_key, previous, target))
        if asked[0].period_key != NO_PERIOD:  # the periods further back
            kept = _locked_counter(db, scope, look, EARLIER)
            previous = int(kept.next_value)
            last = said.get(EARLIER)
            kept.restored_for = found.mark
            if last is not None and last + 1 > previous:
                if last + 1 >= MAX_VALUE:
                    raise _too_high()
                kept.next_value = last + 1
                _record_repair(
                    db,
                    scope=scope,
                    series_code=series_code,
                    period_key=EARLIER,
                    previous=previous,
                    new=last + 1,
                    proven_minimum=last,
                    reason=(
                        f"after a restore: {last} was said to be the highest "
                        "number given in any earlier period"
                    ),
                    repaired_by=actor,
                    repaired_by_name=actor_name,
                )
        return done

    return _on_series(db, scope, series_code, act)


def _check_said(answer: str, said: Mapping[str, int], asked: list[AskedPeriod]) -> None:
    keys = {period.period_key for period in asked}
    if asked[0].period_key != NO_PERIOD:
        keys.add(EARLIER)
    if answer != LAST_GIVEN:
        if said:
            raise NumberingError(
                "number_not_wanted", "This answer takes no number.", field="answer"
            )
        return
    if set(said) - keys:
        raise NumberingError(
            "unknown_period",
            "Nothing waits for that period.",
            field="answer",
        )
    missing = [
        period.period_key
        for period in asked
        if not period.later and period.period_key not in said
    ]
    if EARLIER in keys - set(said):
        missing.append(EARLIER)
    if missing:
        raise NumberingError(
            "number_needed",
            "Give the last number given in the period of the pause and in the one "
            "before it, and the highest in any earlier period; 0 if none was.",
            field="last",
        )


def _new_prefix(
    db: Session,
    scope: Scope,
    series: SeriesRow,
    prefix: str,
    on: date,
    actor: str,
    actor_name: str,
) -> None:
    if series.strict_identity:
        raise NumberingError(
            "immutable_series",
            "The format of this series is fixed: say a number well above any that "
            "can have been given.",
            field="answer",
        )
    looks = [series, *_later_looks(db, scope, series.series_code)]
    if not prefix or prefix in {one.prefix for one in looks}:
        raise NumberingError(
            "prefix_used",
            "Type a prefix this series never had.",
            field="new_prefix",
        )
    look, _ = _in_effect(db, scope, series, on)
    change_format(
        db,
        scope=scope,
        configuration=replace(configuration_of(look), prefix=prefix),
        on=on,
        changed_by=actor,
        changed_by_name=actor_name,
    )


def advance_next_number(
    db: Session,
    *,
    scope: Scope,
    series_code: str,
    period_key: str,
    next_value: int,
    reason: str,
    seen: str,
    actor: str,
    actor_name: str,
) -> Repair:
    """Set a period's next number higher. Anything else changes nothing."""
    if next_value >= MAX_VALUE:
        raise _too_high()
    if next_value < 2:
        raise NumberingError("not_upwards", "Enter a higher number.")

    def act() -> Repair:
        hold_series(db, scope=scope, series_code=series_code, seen=seen)
        repair = advance_to_at_least(
            db,
            scope=scope,
            series_code=series_code,
            period_key=period_key,
            proven_minimum=next_value - 1,
            reason=reason.strip(),
            repaired_by=actor,
            repaired_by_name=actor_name,
        )
        if not repair.changed:
            raise _above(repair.previous_next_value)
        return repair

    return _on_series(db, scope, series_code, act)


__all__ = [
    "LAST_GIVEN",
    "NEW_PREFIX",
    "NOT_ABOVE",
    "AskedPeriod",
    "HistoryEntry",
    "SeriesView",
    "advance_next_number",
    "advanced_number",
    "all_series",
    "answer_after_restore",
    "asked_after_restore",
    "counters",
    "find_series",
    "history",
    "is_period",
    "next_number",
    "series_view",
    "series_views",
    "set_format",
    "withdraw_planned",
]
