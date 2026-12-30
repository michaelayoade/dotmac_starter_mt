"""What a handover of a service needs before anything is written: the one wording
of the day, and that nothing is under way. Nothing here asks or moves money."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from functools import partial
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import ContributionError, active_contributions
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_subscriptions.charges import _row_key, line_state, setup_keys
from dotmac_subscriptions.models import (
    SubscriptionLineCharge,
    SubscriptionNextPeriod,
    SubscriptionPlanChange,
)
from dotmac_subscriptions.money import charge_state, charge_stopped

#: Not settled, withdrawn or voided. No answer at all counts the same.
_OPEN: Final = ("waiting", "needs_a_look", "taken_back")


#: What modules have of a service's use and of charges asked for it, asked before
#: the service is handed away; every giver is asked. A target has
#: ``open(db, tenant_id, contract_id, now) -> [sentences]`` (each stops the
#: handover and says what ends it), and, where it charges use,
#: ``charged_up_to(db, tenant_id, contract_id, now) -> date | None``: the last
#: day of it that stays here; and, where it reads use,
#: ``read_here(db, tenant_id, contract_id, now) -> [(whole, sentence)]``: per
#: service whose extra use is charged, whether the running month is read here
#: from its first day. Shown before this application takes the charging, and
#: taken only with a yes where it isn't whole (D-1320).
USE_OF_SERVICE_POINT: Final = "subscriptions.use_of_service"


def _givers() -> list[Any]:
    try:
        found: tuple[Any, ...] = active_contributions(USE_OF_SERVICE_POINT)
    except ContributionError:  # no application: nothing has any use
        return []
    return [giver.target for giver in found]


def use_charged_up_to(
    db: Session, tenant_id: UUID, contract_id: UUID, now: datetime
) -> date | None:
    days = []
    for giver in _givers():
        said = getattr(giver, "charged_up_to", None)
        if said is not None:
            days.append(said(db, tenant_id, contract_id, now))
    return max((day for day in days if day is not None), default=None)


def use_read_here(
    db: Session, tenant_id: UUID, contract_id: UUID, now: datetime
) -> list[tuple[bool, str]]:
    found: list[tuple[bool, str]] = []
    for giver in _givers():
        said = getattr(giver, "read_here", None)
        if said is not None:
            found += said(db, tenant_id, contract_id, now)
    return found


def first_day_here(last_day_elsewhere: date) -> date:
    """ "Last day charged elsewhere" includes that day. The screen, the import and
    the file all turn it into the first day charged here with this."""
    return last_day_elsewhere + timedelta(days=1)


def _open(db: Session, tenant_id: UUID, state: Any, key: Callable[[], Any]) -> bool:
    """A charge a person stopped is settled too: "Stop" can't be undone."""
    if state is None:
        return True
    if state.state not in _OPEN:
        return False
    # a stopped charge that waited reads "needs a look"
    return state.state != "needs_a_look" or not charge_stopped(db, tenant_id, key())


def under_way(
    db: Session,
    tenant_id: UUID,
    contract: Any,
    *,
    to_elsewhere: bool,
    now: datetime | None = None,
) -> list[str]:
    """Each thing that stops a handover, with what ends it. The caller holds the
    service's lock: otherwise a run can add to it after this looked."""
    found: list[str] = []
    rows = db.scalars(
        select(SubscriptionLineCharge).where(
            SubscriptionLineCharge.tenant_id == tenant_id,
            SubscriptionLineCharge.contract_id == contract.id,
        )
    ).all()
    if any(row.ask_again for row in rows):
        found.append("A period is to be billed again: wait until it is.")
    if any(row.credit_left for row in rows):
        found.append("A credit waits for a person: give or refuse it.")
    if any(
        _open(db, tenant_id, line_state(db, tenant_id, row), partial(_row_key, row))
        for row in rows
    ):
        found.append("A charge is not settled: have it paid, voided or withdrawn.")
    if contract.setup_price:
        # never asked is answered by the handover itself
        once = setup_keys(contract)[-1]
        one_time = charge_state(db, tenant_id, once)
        if one_time is not None and _open(db, tenant_id, one_time, lambda: once):
            found.append("The one-time price is not settled: have it paid or voided.")
    changes = db.scalars(
        select(SubscriptionPlanChange).where(
            SubscriptionPlanChange.tenant_id == tenant_id,
            SubscriptionPlanChange.contract_id == contract.id,
        )
    ).all()
    if any(change.state == "waiting" for change in changes):
        found.append("An upgrade waits for its payment: pay it or take it back.")
    if any(not change.booked and change.state == "applied" for change in changes):
        found.append(
            "A difference of a plan change is not yet billed or credited: let the "
            "charge run do it."
        )
    if db.scalar(
        select(SubscriptionNextPeriod.id)
        .where(
            SubscriptionNextPeriod.tenant_id == tenant_id,
            SubscriptionNextPeriod.contract_id == contract.id,
            SubscriptionNextPeriod.state.in_(("waiting", "held")),
        )
        .limit(1)
    ):
        found.append("A period is being paid ahead: take it back or let it be used.")
    if contract.held_for_payment:
        found.append("Its order waits for payment: have it paid or cancel the line.")
    # coming from elsewhere an ended service has this by itself: the day settles it
    if to_elsewhere and contract.end_owed:
        found.append("The last part of the ended service is still to be billed here.")
    # a month of use belongs to one side, whole (D-1229)
    if to_elsewhere:
        for giver in _givers():
            found += giver.open(db, tenant_id, contract.id, now or datetime.now(UTC))
    return found


__all__ = [
    "USE_OF_SERVICE_POINT",
    "first_day_here",
    "under_way",
    "use_charged_up_to",
    "use_read_here",
]
