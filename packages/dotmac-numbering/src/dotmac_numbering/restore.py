"""The first number of a counter after a restore (D-1795).

A database that was put back has forgotten the numbers given out since its
backup. Before a counter gives its first number after a restore it moves past
them: to the number after the last one the restore tool read from the database
it replaced, or, where that wasn't read, far enough past the highest number
still known. A counter moves once per restore, and only for a period that had
begun on the day of the pause. Never restored: nothing but the one question.

Not read, an estimate can't prove a number free (D-1902): in the period of the
pause, every earlier one, the one after it and a series that never restarts, no
number is given until a person has answered once. The estimate is the proposal.
For the periods before the one before the pause's, the answer is one number, the
highest given in any of them (D-1966): it is kept in the counter of the period
``EARLIER``.

Importing this module installs its setting.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Final

from dotmac_kernel.app_keys import (
    LastRestore,
    last_restore,
    platform_restore_numbers,
    restore_numbers,
)
from dotmac_kernel.cache import Scope, TenantScope
from dotmac_kernel.display import company_day, zone_named
from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    SettingValueType,
    register_specs,
    resolve,
)
from sqlalchemy import func, select
from sqlalchemy.orm import Session

LEFT_FREE: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("numbering"),
    key="numbers_left_free_after_restore",
    value_type=SettingValueType("integer"),
    default=100,
    min_value=100,  # less would switch the protection off
    max_value=1_000_000,
    label="Numbers left free after a restore",
    description=(
        "Used only where the last number given couldn't be read. At least this "
        "many are left free: more where twice what the series gave out in its "
        "last 31 days, for each month the backup is old, is more."
    ),
)
register_specs([LEFT_FREE])

#: The counter that keeps the answer for the earlier periods; no document is
#: numbered from it.
EARLIER: Final = "earlier"

#: How far back "what the series gave out lately" looks.
_LATELY = timedelta(days=31)


@dataclass(frozen=True, slots=True)
class PastRestore:
    #: The restore the counter has now moved for.
    mark: str
    next_value: int
    #: Empty where the counter doesn't have to move.
    reason: str
    #: A person answers before this counter gives a number.
    asks: bool = False
    #: The highest number known to be given out, if any.
    known: int | None = None
    #: The period after the pause's: only a document dated ahead had a number.
    later: bool = False


def past_restore(
    db: Session,
    *,
    scope: Scope,
    series_code: str,
    period_key: str,
    next_value: int,
    restored_for: str | None,
    receipt_model: Any,
    every_period: str,
    said_earlier: Callable[[str], int | None],
) -> PastRestore | None:
    """Where this counter still has to move for the last restore, else None.
    ``next_value`` is what it would give; ``every_period`` the key of a counter
    that never restarts; ``said_earlier`` what was answered for the earlier
    periods for this restore's mark, None where nobody has."""
    found = last_restore(db)
    if found is None or found.mark == restored_for:
        return None
    if isinstance(scope, TenantScope):
        numbers = restore_numbers(db, scope.tenant_id)
    else:
        numbers = platform_restore_numbers(db)
    assert numbers is not None  # there is a restore
    known = numbers.last.get((series_code, period_key))
    day = (
        None if period_key == every_period else _day_of(db, scope, found.restored_until)
    )
    place = 0 if day is None else _periods_from(period_key, day)
    floor = said_earlier(found.mark) if place < -1 and not numbers.read else None
    asks = not numbers.read and place <= 1 and floor is None
    # A period that begins later had no number to lose, unless one is known.
    if known is None and place > 0:
        if not asks:
            return None
        return PastRestore(found.mark, next_value, "", asks=True, later=True)
    if numbers.read:
        if known is None:  # the replaced database had no counter for it
            return PastRestore(found.mark, next_value, "")
        target = known + 1
        reason = f"after a restore: {known} was the last number given before it"
    else:
        free = _left_free(db, scope, series_code, receipt_model, found) * max(
            numbers.times, 1
        )
        target = max(next_value - 1, known or 0) + free + 1
        reason = (
            "after a restore the last number given isn't known: "
            f"{free} number(s) left free"
        )
        if floor is not None and floor + 1 > target:
            target = floor + 1
            reason = f"after a restore: {floor} was said for the earlier periods"
    return PastRestore(
        found.mark,
        max(target, next_value),
        reason,
        asks=asks,
        known=known,
        later=place > 0,
    )


def _periods_from(period_key: str, day: date) -> int:
    """How many periods ``period_key`` (``2026`` or ``2026-12``) lies after the
    period of ``day``; before it, below nought."""
    year, _, month = period_key.partition("-")
    if not month:
        return int(year) - day.year
    return (int(year) - day.year) * 12 + int(month) - day.month


def asked_periods(day: date, reset_policy: str) -> tuple[str, ...]:
    """The period before the pause's, the pause's and the one after it."""
    if reset_policy == "yearly":
        return tuple(f"{day.year + by:04d}" for by in (-1, 0, 1))
    months = (day.year * 12 + day.month - 1 + by for by in (-1, 0, 1))
    return tuple(f"{at // 12:04d}-{at % 12 + 1:02d}" for at in months)


def _day_of(db: Session, scope: Scope, at: datetime) -> date:
    """The company's day of the pause; without a company the UTC day."""
    if isinstance(scope, TenantScope):
        return company_day(db, scope.tenant_id, at)
    return at.astimezone(zone_named("UTC")).date()


def _left_free(
    db: Session,
    scope: Scope,
    series_code: str,
    receipt_model: Any,
    found: LastRestore,
) -> int:
    """Twice what the series gave out in the last 31 days it was used before the
    pause, for each month the backup is old, at least the setting. A series may
    grow, and a gap costs nothing."""
    tenant = scope.tenant_id if isinstance(scope, TenantScope) else None
    latest, given = given_lately(
        db,
        scope=scope,
        series_code=series_code,
        receipt_model=receipt_model,
        until=found.restored_until,
    )
    since = found.restored_from or latest
    months = (
        1 if since is None else max(1, -(-(found.restored_until - since).days // 31))
    )
    return max(2 * given * months, resolve(db, LEFT_FREE, tenant_id=tenant))


def given_lately(
    db: Session,
    *,
    scope: Scope,
    series_code: str,
    receipt_model: Any,
    until: datetime,
) -> tuple[datetime | None, int]:
    """When the series last gave a number before ``until``, and how many it gave
    in the 31 days up to then."""
    where = [
        receipt_model.series_code == series_code,
        receipt_model.allocated_at <= until,
    ]
    if isinstance(scope, TenantScope):
        where.append(receipt_model.tenant_id == scope.tenant_id)
    latest = db.scalar(select(func.max(receipt_model.allocated_at)).where(*where))
    given = 0
    if latest is not None:
        given = db.scalar(
            select(func.count())
            .select_from(receipt_model)
            .where(*where, receipt_model.allocated_at > latest - _LATELY)
        )
    return latest, int(given or 0)
