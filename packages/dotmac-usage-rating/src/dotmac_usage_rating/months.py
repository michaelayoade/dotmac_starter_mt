"""What came of each month of use, so that none stays uncharged in silence: what
was not charged stands on a list with the reason and is tried again."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_kernel.display import settings_display
from dotmac_kernel.money import DEFAULT_ROUNDING
from dotmac_money_flows import charge_state, may_charge, needs_period
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_usage_rating.credits import key_of, not_charged
from dotmac_usage_rating.models import (
    MonthState,
    RatedUsageObligation,
    UsageAllowance,
    UsageMonth,
)
from dotmac_usage_rating.periods import (
    charged_by_others,
    month_of,
    payer_port,
    use_port,
)

#: The detail of a month settled only because another system charges: the run
#: looks at it again, so a handover taken back leaves no month to nobody.
OTHERS: Final = "elsewhere"
#: The detail of a month not read because it is our own reading that is behind.
BEHIND: Final = "our own reading of the reports is behind"
#: How far back a month the run never looked at is picked up.
_BACK: Final = 24
_SETTLED: Final = (MonthState.charged, MonthState.nothing)
#: Not tried again by the run: prepaid use is never asked later; an old month
#: waits for a person.
_LEFT: Final = (MonthState.prepaid_left_out, MonthState.waits_for_press)


def left_out(db: Session, tenant_id: UUID, payer: Any, first: date) -> bool:
    """Whether the month was prepaid use, never asked later: by the account's
    dated terms at the month's last moment, not as it pays today."""
    zone = settings_display(db, tenant_id).timezone
    following = (first + timedelta(days=32)).replace(day=1)
    end = datetime.combine(following, time(), tzinfo=zone) - timedelta(seconds=1)
    return not needs_period(db, tenant_id, payer.billing_account_id, end)


def left_for_good(db: Session, tenant_id: UUID, service_id: UUID, first: date) -> bool:
    """Whether this one month is already listed as left out for good."""
    return bool(
        db.scalar(
            select(UsageMonth.id).where(
                UsageMonth.tenant_id == tenant_id,
                UsageMonth.service_id == service_id,
                UsageMonth.period_start == first,
                UsageMonth.state == MonthState.prepaid_left_out,
            )
        )
    )


def final(db: Session, tenant_id: UUID) -> set[tuple[UUID, date]]:
    """Months left out as prepaid: never asked, also after they pay after use."""
    return {
        (service_id, first)
        for service_id, first in db.execute(
            select(UsageMonth.service_id, UsageMonth.period_start).where(
                UsageMonth.tenant_id == tenant_id,
                UsageMonth.state == MonthState.prepaid_left_out,
            )
        )
    }


def owed(
    db: Session, tenant_id: UUID, service_id: UUID, first: date
) -> list[tuple[RatedUsageObligation, Decimal]]:
    """What of the month was worked out and not asked for, and comes to money."""
    found = []
    for row in _rated(db, tenant_id, service_id, first):
        left = row.net_amount - not_charged(db, tenant_id, row.id)
        if charge_state(db, tenant_id, key_of(row.id)) is None and left >= Decimal(
            "0.005"
        ):
            found.append(
                (row, left.quantize(Decimal("0.01"), rounding=DEFAULT_ROUNDING))
            )
    return found


def _rated(
    db: Session, tenant_id: UUID, service_id: UUID, first: date
) -> list[RatedUsageObligation]:
    return list(
        db.scalars(
            select(RatedUsageObligation).where(
                RatedUsageObligation.tenant_id == tenant_id,
                RatedUsageObligation.usage_reference.like(
                    f"{service_id}:{first.isoformat()}:%"
                ),
            )
        )
    )


def state_of(
    db: Session, tenant_id: UUID, service_id: UUID, first: date, answer: str
) -> MonthState:
    """After a month was worked out as ``answer`` and what could be asked was."""
    if answer in ("not_known", "behind"):
        port = use_port()
        start = None if port is None else port.countable_from(db, tenant_id)
        if start is not None and first < start:
            if charged_by_others(db, tenant_id, service_id):
                return MonthState.nothing  # another system charged it
            return MonthState.before_upgrade
        return MonthState.not_read
    if answer in ("two_customers", "no_price", "part_month"):
        return MonthState(answer)
    if answer == "elsewhere":
        return MonthState.nothing  # nothing of it is this application's
    if not owed(db, tenant_id, service_id, first):
        rated = _rated(db, tenant_id, service_id, first)
        return MonthState.charged if rated else MonthState.nothing
    payers = payer_port()
    payer = payers and payers.payer(db, tenant_id, service_id)
    if payer is None:
        # another system charges it: nothing here waits for a payer (D-1230)
        if charged_by_others(db, tenant_id, service_id):
            return MonthState.nothing
        return MonthState.no_payer
    if left_out(db, tenant_id, payer, first):
        return MonthState.prepaid_left_out
    if not may_charge(db, tenant_id, first):
        return MonthState.charging_off
    return MonthState.not_asked


def keep(
    db: Session,
    tenant_id: UUID,
    service_id: UUID,
    first: date,
    state: MonthState,
    detail: str = "",
) -> None:
    # held until saved: a run and a person don't decide one month past each other
    row = db.scalar(
        select(UsageMonth)
        .where(
            UsageMonth.tenant_id == tenant_id,
            UsageMonth.service_id == service_id,
            UsageMonth.period_start == first,
        )
        .with_for_update()
    )
    if row is None:
        row = UsageMonth(
            id=uuid4(),
            tenant_id=tenant_id,
            service_id=service_id,
            period_start=first,
        )
        db.add(row)
    if (
        state == MonthState.nothing
        and not detail
        and charged_by_others(db, tenant_id, service_id)
        and owed(db, tenant_id, service_id, first)
    ):
        detail = OTHERS
    now = datetime.now(UTC)
    # settled before this result: stamped before the state is written over
    if row.settled_on is None and row.state in _SETTLED and row.detail is None:
        row.settled_on, row.settled_as = now, row.state.value
    if row.settled_on is None and state in _SETTLED and detail != OTHERS:
        row.settled_on, row.settled_as = now, state.value
    row.state = state
    row.detail = detail[:120] or None
    # of a split month nothing is an amount until a person has said how
    unsaid = state in (*_SETTLED, MonthState.part_month)
    due = [] if unsaid else owed(db, tenant_id, service_id, first)
    # a settled month owes only what was worked out and never asked
    row.uncharged = state not in _SETTLED and (row.settled_on is None or bool(due))
    row.amount = sum((left for _, left in due), Decimal(0)) if due else None
    row.currency = due[0][0].currency if due else None
    db.flush()


def waiting(
    db: Session,
    tenant_id: UUID,
    since: date,
    last: date,
    *,
    service_id: UUID | None = None,
) -> list[tuple[UUID, date]]:
    """Months to try again (listed as not charged, unless left for good or to a
    person), and months from ``since`` to
    ``last`` of a service with an allowance that nothing was ever said about."""
    seen: set[tuple[UUID, date]] = set()
    again: list[tuple[UUID, date]] = []
    one = () if service_id is None else (UsageMonth.service_id == service_id,)
    for found, first, uncharged, state, detail in db.execute(
        select(
            UsageMonth.service_id,
            UsageMonth.period_start,
            UsageMonth.uncharged,
            UsageMonth.state,
            UsageMonth.detail,
        ).where(UsageMonth.tenant_id == tenant_id, *one)
    ):
        seen.add((found, first))
        theirs = state == MonthState.nothing and detail == OTHERS
        if theirs or (uncharged and state not in _LEFT):
            again.append((found, first))
    earliest = last
    for _ in range(_BACK - 1):
        earliest = month_of(earliest - timedelta(days=1))[0]
    held = () if service_id is None else (UsageAllowance.service_id == service_id,)
    for found, held_from in db.execute(
        select(UsageAllowance.service_id, func.min(UsageAllowance.effective_from))
        .where(UsageAllowance.tenant_id == tenant_id, *held)
        .group_by(UsageAllowance.service_id)
    ):
        first = max(month_of(since)[0], month_of(held_from)[0], earliest)
        if first < since:  # a month that began before charging is never charged
            first = month_of(first + timedelta(days=32))[0]
        while first <= last:
            if (found, first) not in seen:
                again.append((found, first))
            first = month_of(first + timedelta(days=32))[0]
    return again


__all__ = [
    "BEHIND",
    "OTHERS",
    "final",
    "keep",
    "left_for_good",
    "left_out",
    "owed",
    "state_of",
    "waiting",
]
