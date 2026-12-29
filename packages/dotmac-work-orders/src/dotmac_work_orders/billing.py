"""The amount of a visit as money to be paid: what another module is asked and
told. Who is paid is fixed when the amount is approved; whether it was billed is
asked, never kept here.

Both points are optional: with nobody answering, nothing is billed and nothing
is held.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import ContributionError, partner
from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.suggestions import Suggestion
from sqlalchemy import event, inspect, select
from sqlalchemy.orm import Session, object_session

from dotmac_work_orders.models import WorkOrder

#: ``payee(db, tenant_id, installer_id, day, chosen) -> (supplier | None, own)``
#: and ``companies(db, tenant_id, installer_id, day) -> [(id, name)]``, the ones
#: a person has to choose between (none where there is nothing to choose).
PAYEE_POINT: Final = "work_orders.payee"
#: ``billed(db, tenant_id) -> set of visit ids`` whose cost is counted elsewhere,
#: ``stands(db, tenant_id, visit_id) -> bool``: it is booked, paid or with another
#: application, so its amount stays approved (another question than where its cost
#: is counted), ``elsewhere(db, tenant_id) -> str``: the application contractors
#: are paid from, ``approved(db, tenant_id, visit)``: said in the save that
#: approves, ``sent(db, tenant_id, visit_id) -> str``: the application that has it
#: and has not released it, ``waiting(db, tenant_id, visit_id) -> str``: the
#: sentence while it is asked back, ``kept(db, tenant_id, visit_id)`` and
#: ``asking(db, tenant_id)``: asked back or released and still to be finished,
#: ``to_finish(db, tenant_id, now, limit)``, ``finished(db, tenant_id, visit_id)``
#: and ``finishing_failed(...)``: the kept press, for the job,
#: ``ask_back(...)`` and ``leave(...)``,
#: ``why_held(db, tenant_id, visit_id) -> str``: why the visit can't come off its
#: bill, and ``release(db, tenant_id, visit_id)``: it comes off, or refused.
BILLED_POINT: Final = "work_orders.billed"
_DONE = ("completed", "approved")
_STANDS = "The amount is approved. Take it back to change it."


@dataclass(frozen=True, slots=True)
class ApprovedVisit:
    """One approved amount, as another module may read it."""

    id: UUID
    number: str
    installer_id: UUID
    day: date
    amount: Decimal
    currency: str
    approved_at: datetime
    payee_id: UUID | None
    own_staff: bool
    project_id: UUID | None


def _asked(point: str) -> Any:
    try:
        return partner(point)
    except ContributionError:
        return None


def visit_day(db: Session, row: WorkOrder, fallback: datetime) -> date:
    """The day the work was done."""
    at = row.completed_at or row.scheduled_start or fallback
    return company_day(db, row.tenant_id, at)


def paid_companies(ctx: Any, record_id: UUID) -> list[Suggestion]:
    road = _asked(PAYEE_POINT)
    row = ctx.db.get(WorkOrder, record_id)
    if road is None or row is None or row.tenant_id != ctx.tenant_id:
        return []
    if row.installer_id is None:
        return []
    day = visit_day(ctx.db, row, ctx.now)
    return [
        Suggestion(str(found), name, "")
        for found, name in road.companies(ctx.db, ctx.tenant_id, row.installer_id, day)
    ]


def fix_payee(row: WorkOrder, chosen: object, now: datetime) -> None:
    """Kept on the visit at approval, so a later move to another company, or to
    the staff, changes nothing."""
    road = _asked(PAYEE_POINT)
    db = object_session(row)
    row.earning_payee_id, row.earning_own_staff = None, False
    if road is None or db is None or row.installer_id is None:
        return
    row.earning_payee_id, row.earning_own_staff = road.payee(
        db,
        row.tenant_id,
        row.installer_id,
        visit_day(db, row, now),
        UUID(str(chosen)) if chosen else None,
    )


def held_by_bill(row: WorkOrder) -> str:
    road = _asked(BILLED_POINT)
    db = object_session(row)
    if road is None or db is None:
        return ""
    return str(road.why_held(db, row.tenant_id, row.id))


def stands_elsewhere(row: WorkOrder) -> bool:
    road = _asked(BILLED_POINT)
    if road is None:
        return False
    db = object_session(row)
    return db is not None and bool(road.stands(db, row.tenant_id, row.id))


def let_go(row: WorkOrder) -> None:
    """Every press that takes an approval off a visit: whoever bills it takes
    the visit off what is not booked, or refuses."""
    road = _asked(BILLED_POINT)
    if road is None:
        return
    db = object_session(row)
    if db is not None:
        road.release(db, row.tenant_id, row.id)


def paid_elsewhere(db: Session, tenant_id: UUID) -> str:
    road = _asked(BILLED_POINT)
    return "" if road is None else str(road.elsewhere(db, tenant_id))


def say_approved(row: WorkOrder, now: datetime) -> None:
    """In the save that approves the amount: whoever pays it from another
    application is told with it, or the approval is refused."""
    road = _asked(BILLED_POINT)
    db = object_session(row)
    if road is None or db is None or row.installer_id is None:
        return
    if not row.earning_amount or not road.elsewhere(db, row.tenant_id):
        return
    road.approved(db, row.tenant_id, _as_approved(db, row, now))


def sent_elsewhere(db: Session, tenant_id: UUID, visit_id: UUID) -> str:
    road = _asked(BILLED_POINT)
    return "" if road is None else str(road.sent(db, tenant_id, visit_id))


def asked_back_words(db: Session, tenant_id: UUID, visit_id: UUID) -> str:
    road = _asked(BILLED_POINT)
    return "" if road is None else str(road.waiting(db, tenant_id, visit_id))


def kept_there(db: Session, tenant_id: UUID, visit_id: UUID) -> bool:
    """Asked back, or released and waiting to be pressed again."""
    road = _asked(BILLED_POINT)
    return road is not None and bool(road.kept(db, tenant_id, visit_id))


def presses_to_finish(
    db: Session, tenant_id: UUID, now: datetime, limit: int
) -> list[Any]:
    road = _asked(BILLED_POINT)
    return [] if road is None else list(road.to_finish(db, tenant_id, now, limit))


def press_done(db: Session, tenant_id: UUID, visit_id: UUID) -> None:
    road = _asked(BILLED_POINT)
    if road is not None:
        road.finished(db, tenant_id, visit_id)


def press_failed(
    db: Session,
    tenant_id: UUID,
    visit_id: UUID,
    why: str,
    now: datetime,
    limit: int,
    for_good: bool,
) -> None:
    road = _asked(BILLED_POINT)
    if road is not None:
        road.finishing_failed(db, tenant_id, visit_id, why, now, limit, for_good)


def anything_asked(db: Session, tenant_id: UUID) -> bool:
    road = _asked(BILLED_POINT)
    return road is not None and bool(road.asking(db, tenant_id))


def ask_it_back(row: WorkOrder, press: str, why: str, by: UUID, now: datetime) -> None:
    road = _asked(BILLED_POINT)
    db = object_session(row)
    if road is not None and db is not None:
        road.ask_back(db, row.tenant_id, row.id, press, why, by, now)


def leave_it(row: WorkOrder) -> None:
    road = _asked(BILLED_POINT)
    db = object_session(row)
    if road is not None and db is not None:
        road.leave(db, row.tenant_id, row.id)


def _as_approved(db: Session, row: WorkOrder, approved_at: datetime) -> ApprovedVisit:
    assert row.installer_id is not None
    return ApprovedVisit(
        row.id,
        row.public_id,
        row.installer_id,
        visit_day(db, row, approved_at),
        Decimal(row.earning_amount or 0),
        str(row.earning_currency),
        approved_at,
        row.earning_payee_id,
        bool(row.earning_own_staff),
        row.project_id,
    )


def billed_visits(db: Session, tenant_id: UUID) -> Collection[UUID]:
    road = _asked(BILLED_POINT)
    return () if road is None else road.billed(db, tenant_id)


class ApprovedVisits:
    """What the visits with an approved amount are, for whoever bills them."""

    def approved(
        self, db: Session, tenant_id: UUID, ids: Sequence[UUID] | None = None
    ) -> list[ApprovedVisit]:
        where = [
            WorkOrder.tenant_id == tenant_id,
            WorkOrder.earning_approved_at.is_not(None),
            WorkOrder.status.in_(_DONE),
            WorkOrder.installer_id.is_not(None),
            WorkOrder.earning_amount > 0,
        ]
        if ids is not None:
            where.append(WorkOrder.id.in_(ids))
        rows = db.scalars(
            select(WorkOrder).where(*where).order_by(WorkOrder.earning_approved_at)
        )
        return [_as_approved(db, row, row.earning_approved_at) for row in rows]


def _keep_old(row: WorkOrder, value: object, old: object, initiator: object) -> None:
    """Loads what stood, so the check below compares with it."""


for _held in (
    WorkOrder.earning_approved_at,
    WorkOrder.earning_amount,
    WorkOrder.earning_currency,
    WorkOrder.earning_payee_id,
):
    event.listen(_held, "set", _keep_old, active_history=True)


@event.listens_for(Session, "before_flush")
def _approved_amount_stands(
    session: Session, flush_context: object, instances: object
) -> None:
    """An approved amount is not changed by an edit, on any road."""
    for row in session.dirty:
        if not isinstance(row, WorkOrder):
            continue
        state = inspect(row)
        approval = state.attrs.earning_approved_at.history
        # approved before this save, and not approved or taken back by it
        if approval.has_changes() or row.earning_approved_at is None:
            continue
        for name in ("earning_amount", "earning_currency", "earning_payee_id"):
            past = state.attrs[name].history
            if past.has_changes() and list(past.added) != list(past.deleted):
                raise ConflictError(_STANDS)


__all__ = [
    "BILLED_POINT",
    "PAYEE_POINT",
    "ApprovedVisit",
    "ApprovedVisits",
    "anything_asked",
    "ask_it_back",
    "asked_back_words",
    "billed_visits",
    "fix_payee",
    "held_by_bill",
    "kept_there",
    "leave_it",
    "press_done",
    "press_failed",
    "presses_to_finish",
    "let_go",
    "paid_companies",
    "paid_elsewhere",
    "say_approved",
    "sent_elsewhere",
    "stands_elsewhere",
    "visit_day",
]
