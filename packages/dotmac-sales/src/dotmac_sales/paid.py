"""An order waits for its payment: until enough is booked for it, nothing is
told as sold, so no visit, stock or service follows from a choice alone.

The job asks what is booked for the order: its deposit rows. Whoever books
money that arrived another way (a pay link) keeps such a row too.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import ROUND_UP, Decimal
from typing import Any
from uuid import UUID

from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.audit_record import running_job
from dotmac_kernel.commands import Key
from dotmac_kernel.jobs import JobOutcome
from dotmac_kernel.lists import STAFF, ListContext
from dotmac_kernel.record_actions import carry_out
from dotmac_kernel.settings_resolver import holds_since, resolve
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_sales import coverage, service
from dotmac_sales.handover import (
    coverage_check,
    delivered,
    hold_lines,
    left_total,
)
from dotmac_sales.models import Lead, OrderPayment, SalesOrder
from dotmac_sales.settings import (
    ORDER_HOLD_UNKNOWN_COVERAGE,
    ORDER_PAY_PERCENT,
    ORDER_UNPAID_DAYS,
)

logger = logging.getLogger(__name__)
#: ``(db, tenant_id, order) -> bool``: this order's customer is billed
#: afterwards. Offered by the composition with billing; without it nobody is.
PAYS_AFTERWARDS: list[Callable[[Session, UUID, SalesOrder], bool]] = []
#: ``(db, tenant_id, order) -> Decimal | None``: what billing has received for
#: the order, told to sales or not yet; None where it can't be known. Offered by
#: the composition with billing.
MONEY_HELD: list[Callable[[Session, UUID, SalesOrder], Decimal | None]] = []
#: ``(db, tenant_id, order) -> bool``: a payment or a transfer proof for the
#: order is waiting.
MONEY_COMING: list[Callable[[Session, UUID, SalesOrder], bool]] = []
#: ``(db, tenant_id, order) -> bool``: no payment could be taken for it as it
#: stands (the customer has not exactly one billing account).
CANNOT_BE_PAID: list[Callable[[Session, UUID, SalesOrder], bool]] = []
#: ``(db, tenant_id, order, row_id)``: money taken back, the order not held.
TAKEN_BACK_TOLD: list[Callable[[Session, UUID, SalesOrder, UUID], None]] = []
#: ``(db, tenant_id, order)``: tells the salesperson an order ended unpaid.
ENDED_TOLD: list[Callable[[Session, UUID, SalesOrder], None]] = []
#: ``(db, tenant_id, order)``: sends an order's pay link and clears its mark.
SEND_LINK: list[Callable[[Session, UUID, SalesOrder], None]] = []
#: ``(db, tenant_id, order) -> str | None``: a new pay link for the order; None
#: where none can be made. Offered by the composition with billing.
PAY_LINK: list[Callable[[Session, UUID, SalesOrder], str | None]] = []
#: ``(db, tenant_id, order) -> bool``: something of the order is invoiced.
INVOICED: list[Callable[[Session, UUID, SalesOrder], bool]] = []
#: ``(db, tenant_id, order)``: tells a person a paid order can't be delivered.
NOT_SERVED_TOLD: list[Callable[[Session, UUID, SalesOrder], None]] = []
#: ``(db, tenant_id, order)``: tells a person an order waits for a coverage check.
NOT_KNOWN_TOLD: list[Callable[[Session, UUID, SalesOrder], None]] = []
#: ``(db, tenant_id, order)``: tells a person an order waits again.
HELD_TOLD: list[Callable[[Session, UUID, SalesOrder], None]] = []


def due_in_advance(db: Session, order: SalesOrder) -> Decimal:
    """What is due before anything is delivered. A customer billed afterwards
    (postpaid, with its payment days) owes nothing yet; anybody else, and one
    whose terms are unknown, the whole of what is left of the order. So does an
    order a visitor's choice of a plan made, whatever the terms say later."""
    if not _in_full(order) and any(
        ask(db, order.tenant_id, order) for ask in PAYS_AFTERWARDS
    ):
        return Decimal("0.00")
    return left_total(order)


def _in_full(order: SalesOrder) -> bool:
    return getattr(order, "choice_unpaid_days", None) is not None


def _percent(db: Session, order: SalesOrder) -> int:
    if _in_full(order):
        return 100
    return int(resolve(db, ORDER_PAY_PERCENT, tenant_id=order.tenant_id))


def required(db: Session, order: SalesOrder) -> Decimal:
    """How much must be booked before the order is confirmed. Without billing
    nothing can be booked, so nothing is waited for."""
    if not MONEY_HELD:
        return Decimal("0.00")
    return (due_in_advance(db, order) * _percent(db, order) / 100).quantize(
        Decimal("0.01"), rounding=ROUND_UP
    )


def _answer(db: Session, order: SalesOrder) -> str:
    """Coverage asked again, now, at the place the service goes to. No place, or
    nobody with an opinion, is not known."""
    lead_id = order.quote.lead_id
    lead = None if lead_id is None else db.get(Lead, lead_id)
    if lead is None or lead.installation_place_id is None:
        return coverage.UNKNOWN
    at = (lead.installation_latitude, lead.installation_longitude)
    point = None if None in at else (float(at[0]), float(at[1]))
    found = coverage.ask(db, order.tenant_id, lead.installation_place_id, point)
    return coverage.UNKNOWN if found is None else found.reachable


def not_served(db: Session, order: SalesOrder) -> bool:
    """A no at the place: it also stops the pay link and the unpaid end."""
    return _answer(db, order) == coverage.NO


def _needs_yes(db: Session, order: SalesOrder) -> bool:
    """By what is sold; where that says nothing, by the company's setting."""
    said = coverage_check(db, order) if order.lines else None
    if said is not None:
        return said
    return bool(resolve(db, ORDER_HOLD_UNKNOWN_COVERAGE, tenant_id=order.tenant_id))


def coverage_unknown(db: Session, order: SalesOrder) -> bool:
    """Where the order needs a clear yes and nobody says it. It stops no
    payment, only what follows from one."""
    return _needs_yes(db, order) and _answer(db, order) != coverage.YES


def _not_deliverable(db: Session, order: SalesOrder) -> bool:
    if not_served(db, order):
        told = NOT_SERVED_TOLD
    elif coverage_unknown(db, order):
        told = NOT_KNOWN_TOLD
    else:
        return False
    for tell in told:
        tell(db, order.tenant_id, order)
    return True


service.NOT_DELIVERABLE[:] = [_not_deliverable]


def waits_said(db: Session, order: SalesOrder) -> str:
    """Which amount a waiting order waits for, and why; and why a confirmed
    one still waits to be handed over."""
    if order.status == "confirmed" and order.lines_pending and order.customer_ref:
        if not_served(db, order):
            return "A person: not sold at this place"
        return "A person: coverage not known" if coverage_unknown(db, order) else ""
    if order.status != "waiting_payment":
        return ""
    if not_served(db, order):
        return "A person: not sold at this place"
    # the money first, as the job looks at it
    if in_hand(db, order) >= required(db, order) and coverage_unknown(db, order):
        return "A person: coverage not known"
    if not MONEY_HELD:
        return "Nothing: no billing here"
    due, percent = due_in_advance(db, order), _percent(db, order)
    if not due:
        return "Nothing: billed afterwards"
    if not percent:
        return "Nothing: no payment is asked first"
    have = in_hand(db, order)
    if unknown(db, order):
        return "A person: what was paid can't be told apart (a shared invoice)"
    still = max(required(db, order) - have, Decimal("0"))
    return (
        f"{order.currency} {still:,.2f} "
        f"({percent}% of {due:,.2f} due in advance, {have:,.2f} received)"
    )


def deposited(db: Session, order: SalesOrder) -> Decimal:
    """Deposits taken for the order less what was given back."""
    rows = db.execute(
        select(OrderPayment.step, OrderPayment.amount).where(
            OrderPayment.tenant_id == order.tenant_id,
            OrderPayment.order_id == order.id,
        )
    ).all()
    signs = {"deposit": 1, "refund": -1}
    return sum(
        (row.amount * signs.get(str(row.step), 0) for row in rows), Decimal("0.00")
    )


def _held(db: Session, order: SalesOrder) -> list[Decimal | None]:
    return [ask(db, order.tenant_id, order) for ask in MONEY_HELD]


def unknown(db: Session, order: SalesOrder) -> bool:
    """An invoice of the order carries something else too: nobody is asked for
    money, and nothing is held or ended, on that answer."""
    return None in _held(db, order)


def in_hand(db: Session, order: SalesOrder) -> Decimal:
    """The deposit rows, or what billing has received if that is more: money it
    has booked and not yet told, and money paid straight on the invoice."""
    held = sum((one for one in _held(db, order) if one is not None), Decimal("0"))
    return max(deposited(db, order), held)


def _taken(db: Session, tenant_id: UUID) -> list[tuple[UUID, UUID]]:
    """(order, its newest taking back) for confirmed orders nobody looked at.
    Only money taken back puts an order back, never a comparison alone."""
    rows = db.execute(
        select(OrderPayment.order_id, OrderPayment.id, SalesOrder.held_by)
        .join(SalesOrder, SalesOrder.id == OrderPayment.order_id)
        .where(
            OrderPayment.tenant_id == tenant_id,
            OrderPayment.step == "refund",
            OrderPayment.received_reference.like("back:%"),
            SalesOrder.status == "confirmed",
        )
        .order_by(OrderPayment.created_at)
    ).all()
    latest = {row.order_id: (row.id, row.held_by) for row in rows}
    return [(order, new) for order, (new, seen) in latest.items() if new != seen]


def _reached_before(db: Session, order: SalesOrder) -> bool:
    """Whether the deposits had reached the amount before money was taken back."""
    back = db.scalars(
        select(OrderPayment.amount).where(
            OrderPayment.tenant_id == order.tenant_id,
            OrderPayment.order_id == order.id,
            OrderPayment.step == "refund",
            OrderPayment.received_reference.like("back:%"),
        )
    ).all()
    # what was asked when it was confirmed; a percentage changed since is not it
    asked = order.asked_amount
    if asked is None:
        asked = required(db, order)
    return deposited(db, order) + sum(back, Decimal("0")) >= asked


def _still_asked(db: Session, order: SalesOrder) -> Decimal:
    now = required(db, order)
    return now if order.asked_amount is None else min(order.asked_amount, now)


def _hold(db: Session, ctx: ListContext, order: SalesOrder, row_id: UUID) -> bool:
    """Whether the order waits again. Not one a person confirmed without
    payment, nor one that never had the amount, still has it, or is invoiced
    (its invoice is chased). Nothing running is cut off."""
    if order.status != "confirmed" or order.held_by == row_id:
        return False
    short = (
        not order.unpaid_by_choice
        and not unknown(db, order)
        # the lower of what was asked then and what is asked today: a percentage
        # changed since holds no order
        and in_hand(db, order) < _still_asked(db, order)
        and _reached_before(db, order)
        and not any(ask(db, order.tenant_id, order) for ask in INVOICED)
    )
    if short:
        carry_out(
            ctx,
            SalesOrder,
            "held",
            order.id,
            key=Key("job", f"order-held:{row_id}"),
        )
    order.held_by = row_id
    db.flush()
    if not short:
        for tell in TAKEN_BACK_TOLD:
            tell(db, order.tenant_id, order, row_id)
    if short:
        hold_lines(db, order)
        for tell in HELD_TOLD:
            tell(db, order.tenant_id, order)
    return short


def _alone(
    sessions: Any,
    tenant_id: UUID,
    order_id: UUID,
    do: Callable[[Session, ListContext, SalesOrder], bool],
) -> bool | None:
    """One order in a save of its own: a fault on it is tried again next run and
    stops nobody else's. None: a fault, counted in the run's outcome."""
    try:
        with sessions.transaction() as db:
            order = db.scalar(
                select(SalesOrder)
                .where(SalesOrder.tenant_id == tenant_id, SalesOrder.id == order_id)
                .with_for_update(skip_locked=True)
            )
            if order is None:
                return False
            now = datetime.now(UTC)
            ctx = ListContext(
                db, tenant_id, None, running_job() or "", now, audience=STAFF
            )
            return do(db, ctx, order)
    except Exception:
        logger.exception("order %s not moved", order_id)
        return None


def _nothing_in(db: Session, order: SalesOrder) -> bool:
    return (
        order.held_by is None
        # nobody could have paid it: not ended
        and order.customer_ref is not None
        and not not_served(db, order)
        and not any(ask(db, order.tenant_id, order) for ask in CANNOT_BE_PAID)
        and not unknown(db, order)
        and not in_hand(db, order)
        and not any(ask(db, order.tenant_id, order) for ask in MONEY_COMING)
    )


def _days_set_at(db: Session, tenant_id: UUID) -> datetime | None:
    return holds_since(db, ORDER_UNPAID_DAYS, tenant_id=tenant_id)


def _move(db: Session, ctx: ListContext, order: SalesOrder, days: int) -> bool:
    """Whether a waiting order was confirmed."""
    if order.status != "waiting_payment":
        return False
    if in_hand(db, order) < required(db, order):
        since = order.created_at.replace(tzinfo=order.created_at.tzinfo or UTC)
        # an order of a visitor's choice has its own days, kept with it
        own = getattr(order, "choice_unpaid_days", None)
        if own is not None:
            days = own
        elif days:
            # a new number of days counts from when it was set
            since = max(since, _days_set_at(db, order.tenant_id) or since)
        if days and since < ctx.now - timedelta(days=days) and _nothing_in(db, order):
            carry_out(
                ctx,
                SalesOrder,
                "lapse",
                order.id,
                key=Key("job", f"order-lapse:{order.id}"),
            )
            if order.status != "cancelled":
                return False
            for tell in ENDED_TOLD:
                tell(db, order.tenant_id, order)
        return False
    if _not_deliverable(db, order):
        return False
    asked = required(db, order)
    carry_out(
        ctx,
        SalesOrder,
        "paid",
        order.id,
        key=Key("job", f"order-paid:{order.id}:{order.held_by}"),
    )
    if order.status != "confirmed":
        return False  # the step wasn't done: nothing is handed over
    order.asked_amount = asked
    service.deliver(db, order, order.quote, now=ctx.now)
    return True


def _counted(name: str, ran: list[bool | None]) -> dict[str, int]:
    return {name: ran.count(True), "failed": ran.count(None)}


def _send_again(db: Session, ctx: ListContext, order: SalesOrder) -> bool:
    for send in SEND_LINK:
        send(db, order.tenant_id, order)
    return True


def confirm_paid_orders(sessions: Any, scope: object, context: Any) -> JobOutcome:
    """Confirms each waiting order that enough is booked for, and only then
    hands its lines to whoever delivers. A cancelled one is never revived.
    Writes nothing on an order it leaves as it is."""
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    with sessions.transaction() as db:
        back = _taken(db, tenant_id)
        days = int(resolve(db, ORDER_UNPAID_DAYS, tenant_id=tenant_id))
        waiting = db.scalars(
            select(SalesOrder.id)
            .where(
                SalesOrder.tenant_id == tenant_id,
                SalesOrder.status == "waiting_payment",
            )
            .order_by(SalesOrder.created_at, SalesOrder.id)
        ).all()
        unsent = db.scalars(
            select(SalesOrder.id).where(
                SalesOrder.tenant_id == tenant_id,
                SalesOrder.status == "waiting_payment",
                SalesOrder.pay_link_unsent.is_(True),
            )
        ).all()
    ran: list[bool | None] = []
    for order_id in unsent:
        sent = _alone(sessions, tenant_id, order_id, _send_again)
        ran.append(None if sent is None else False)
    for order_id, row_id in back:
        held = _alone(
            sessions,
            tenant_id,
            order_id,
            lambda db, ctx, order, row=row_id: _hold(db, ctx, order, row),
        )
        ran.append(None if held is None else False)
    ran += [
        _alone(
            sessions,
            tenant_id,
            order_id,
            lambda db, ctx, order: _move(db, ctx, order, days),
        )
        for order_id in waiting
    ]
    return JobOutcome(counters=_counted("confirmed", ran))


def mark_fulfilled(sessions: Any, scope: object, context: Any) -> JobOutcome:
    """Keeps the moment every line of an order was handed over, once."""
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")

    def mark(db: Session, ctx: ListContext, order: SalesOrder) -> bool:
        if order.fulfilled_at is not None or order.status != "confirmed":
            return False
        if order.lines_pending:  # held back where it couldn't be served: again
            service.deliver(db, order, order.quote, now=ctx.now)
        if not delivered(db, order.tenant_id, order.lines):
            return False
        order.fulfilled_at = ctx.now
        write_audit_event(
            db,
            tenant_id=order.tenant_id,
            actor_type="system",
            actor_id=None,
            action="sales.order.fulfilled",
            entity_type="sales.order",
            entity_id=str(order.id),
        )
        return True

    with sessions.transaction() as db:
        found = db.scalars(
            select(SalesOrder.id).where(
                SalesOrder.tenant_id == tenant_id,
                SalesOrder.status == "confirmed",
                SalesOrder.fulfilled_at.is_(None),
            )
        ).all()
    ran = [_alone(sessions, tenant_id, order_id, mark) for order_id in found]
    return JobOutcome(counters=_counted("fulfilled", ran))


__all__ = [
    "HELD_TOLD",
    "PAYS_AFTERWARDS",
    "confirm_paid_orders",
    "deposited",
    "due_in_advance",
    "required",
    "waits_said",
]
