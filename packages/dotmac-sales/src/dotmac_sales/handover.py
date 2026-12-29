"""What is sold goes to whoever delivers it.

Accepting a quote says ``sales.order_line.sold.v1`` once per order line. A module
that makes something of a line (a subscription, a service, a project, a visit, a
delivery from stock) listens for it, keyed by the line, so it makes it once.
Cancelling the order says ``sales.order.cancelled.v1`` once, with the order's id
alone: what was made of its lines is let go by the module that made it. One line
cancelled on its own says ``sales.order_line.cancelled.v1`` once, with ids
alone; no road changes a line's quantity. A line can be cancelled only while
nobody has started on it: a module that answers ``state`` has, unless it also
answers ``started(db, tenant_id, line_id)`` False, and then lets go: in the
cancel's own save by an optional ``let_go(ctx, line_id, right)``, ``right`` the
one the cancel asked, else on the event.
To be counted, and to say it charges for the line itself, it contributes the
kernel's ``Partner`` to ``sales.line_work``; its ``target`` has:

* optionally ``delivery(db, tenant_id, line_kind, catalogue_ref)``:
  ``"delivers"`` (it hands over lines like this, taken or not yet),
  ``"nothing"`` (there is nothing to hand over: a fee) or ``""``;
* ``state(db, tenant_id, line_id)``: ``""`` not mine, ``"open"`` or ``"done"``
  (a delivery in parts is open until all of it is delivered);
* ``bills_itself(db, tenant_id, line_kind, catalogue_ref)``: True when the
  order's invoice must leave this line to it;
* optionally ``billed_words``, said on such a line once it is taken, or
  ``said(db, tenant_id, line_id)`` where the words differ by line;
* optionally ``running(db, tenant_id, line_id)``: what of the line is running,
  in words, or "", with ``running_right``, the right those words ask of a
  reader of the order;
* optionally ``offered(db, tenant_id, place_id)``: the plans for sale there to
  anybody, as ``(reference, name, price, currency, how often)``, and optionally
  ``version of the price`` and ``quantity`` (the price is for all of it);
* optionally ``would_refuse(db, tenant_id, payload)``: why the sold word
  ``payload`` could not be taken, keeping nothing; "": it could;
* optionally ``staff_plans(db, tenant_id)``, the plans staff may put on a quote
  as ``(reference, words)``, with ``for_line(db, tenant_id, reference, currency,
  customer_id, place_id)``: ``(name, price before VAT, version)`` or None; and
  ``quote_line_note(db, tenant_id, reference, currency, customer_id, place_id,
  priced_from, unit_price)``: what staff should know of a line before the
  customer agrees, or "";
* optionally ``staff_goods(db, tenant_id)``, the goods staff may put on a quote
  as ``(reference, words)`` (the words say a name and a code, never a cost, a
  quantity or a store), with ``goods_name(db, tenant_id, reference)``: the
  goods' name while they are still sold, or None. The price is typed by staff;
* optionally ``why_not(db, tenant_id, line_id)``: why it has left a line of its
  own untaken, said on the line.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import (
    ContributionError,
    active_contributions,
    held_by,
)
from dotmac_kernel.lists import ActionRefused, ListContext
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_sales.models import (
    Lead,
    OrderPayment,
    Quote,
    SalesOrder,
    SalesOrderLine,
)
from dotmac_sales.settings import CLOSE_OPEN_ORDERS

LINE_WORK_POINT: Final = "sales.line_work"


#: Before the plan's version on a quote or order line; `subscriptions.sold`
#: reads the same words (neither module imports the other's constant).
PRICE_VERSION: Final = "plan_version:"


@dataclass(frozen=True, slots=True)
class OfferedPlan:
    """A plan anybody may buy: what a line of it names, its price before VAT and
    how often it is billed."""

    reference: str
    name: str
    price: Decimal
    currency: str
    every: str
    #: The published version the price and its terms are from; "": not said.
    version: str = ""
    #: How many the price is for; ``price`` is already all of them.
    quantity: Decimal = Decimal(1)


def would_refuse(db: Session, tenant_id: UUID, payload: Mapping[str, object]) -> str:
    """Why whoever bills a sold line could not take it as it stands; "": nothing
    says so. Asked with the word a sale would say, before it is said."""
    for entry in active_contributions(LINE_WORK_POINT):
        target: Any = entry.target  # type: ignore[attr-defined]
        ask = getattr(target, "would_refuse", None)
        if ask is None or not target.bills_itself(
            db, tenant_id, payload.get("line_kind"), payload.get("catalogue_ref")
        ):
            continue
        if said := (_held(entry) or ask(db, tenant_id, payload)):
            return str(said)
    return ""


def offered(db: Session, tenant_id: UUID, place_id: UUID | None) -> list[OfferedPlan]:
    """The plans for sale at the place to somebody nobody knows yet; no module
    that sells plans: none."""
    return [
        OfferedPlan(*row)
        for entry in active_contributions(LINE_WORK_POINT)
        if hasattr(entry.target, "offered")
        for row in entry.target.offered(  # type: ignore[attr-defined]
            db, tenant_id, place_id
        )
    ]


def _selling() -> list[Any]:
    try:
        entries = active_contributions(LINE_WORK_POINT)
    except ContributionError:
        return []
    return [
        entry.target  # type: ignore[attr-defined]
        for entry in entries
        if hasattr(entry.target, "for_line")  # type: ignore[attr-defined]
    ]


def sells_plans() -> bool:
    return bool(_selling())


def staff_plans(db: Session, tenant_id: UUID) -> list[tuple[str, str]]:
    return [one for seller in _selling() for one in seller.staff_plans(db, tenant_id)]


def _keeping_goods() -> list[Any]:
    try:
        entries = active_contributions(LINE_WORK_POINT)
    except ContributionError:
        return []
    return [
        entry.target  # type: ignore[attr-defined]
        for entry in entries
        if hasattr(entry.target, "staff_goods")  # type: ignore[attr-defined]
    ]


def sells_goods() -> bool:
    return bool(_keeping_goods())


def staff_goods(db: Session, tenant_id: UUID) -> list[tuple[str, str]]:
    return [
        one for keeper in _keeping_goods() for one in keeper.staff_goods(db, tenant_id)
    ]


def goods_name(db: Session, tenant_id: UUID, reference: str) -> str | None:
    for keeper in _keeping_goods():
        found = keeper.goods_name(db, tenant_id, reference)
        if found is not None:
            return str(found)
    return None


def for_line(
    db: Session,
    tenant_id: UUID,
    reference: str,
    currency: str,
    customer_id: UUID | None,
    place_id: UUID | None,
) -> tuple[str, Decimal, str] | None:
    """A plan's name, price before VAT and version, for a line of a quote."""
    for seller in _selling():
        found = seller.for_line(
            db, tenant_id, reference, currency, customer_id, place_id
        )
        if found is not None:
            return found
    return None


def line_notes(
    db: Session,
    tenant_id: UUID,
    lines: Sequence[Any],
    currency: str,
    customer_id: UUID | None,
    place_id: UUID | None,
) -> list[str]:
    """What the seller of each plan line of a quote says of it now, with the
    line's number."""
    found = []
    for seller in _selling():
        note = getattr(seller, "quote_line_note", None)
        if note is None:
            continue
        for line in sorted(lines, key=lambda one: one.position):
            if line.line_kind != _PLAN or not line.catalogue_ref:
                continue
            said = note(
                db,
                tenant_id,
                line.catalogue_ref,
                currency,
                customer_id,
                place_id,
                line.pricing_snapshot_ref or "",
                line.unit_price,
            )
            if said:
                found.append(f"Line {line.position}: {said}")
    return found


LINE_SOLD_EVENT: Final = "sales.order_line.sold.v1"
ORDER_CANCELLED_EVENT: Final = "sales.order.cancelled.v1"
LINE_CANCELLED_EVENT: Final = "sales.order_line.cancelled.v1"
#: Staff said which plan an installation line is for.
PLAN_CHOSEN_EVENT: Final = "sales.order_line.plan_chosen.v1"
_PLAN = "running_service"
_FEE = "fee"
NOT_TAKEN: Final = "Not taken by the module that bills it yet"


def net(line: SalesOrderLine) -> Decimal:
    """What was agreed for a line before VAT: its ``amount`` holds the VAT,
    and its share of any discount is already off."""
    return line.amount - line.tax_amount


def cancelled_total(lines: Sequence[SalesOrderLine]) -> Decimal:
    """What the cancelled lines came to, VAT included."""
    return sum(
        (line.amount for line in lines if line.status == "cancelled"),
        Decimal("0.00"),
    )


def left_total(order: SalesOrder) -> Decimal:
    """What is left of the accepted total: money and deposits count from this.
    The accepted total itself is never rewritten."""
    return order.total - cancelled_total(order.lines)


def _billers(db: Session, tenant_id: UUID, line: SalesOrderLine) -> list[Any]:
    """The modules that say they charge for a line like this themselves. One
    that is switched off counts only for a line it has already taken: an
    untaken one is charged here, never left uncharged."""
    return [
        entry.target  # type: ignore[attr-defined]
        for entry in active_contributions(LINE_WORK_POINT)
        if entry.target.bills_itself(  # type: ignore[attr-defined]
            db, tenant_id, line.line_kind, line.catalogue_ref
        )
    ]


def bills_itself(db: Session, tenant_id: UUID, line: SalesOrderLine) -> bool:
    return bool(_billers(db, tenant_id, line))


def coverage_check(db: Session, order: SalesOrder) -> bool | None:
    """What the offers of an order say of a coverage check. True: one of them
    needs a yes. False: every one needs none. None: the company's rule."""
    live = [line for line in order.lines if line.status != "cancelled"]
    there = {line.position for line in live}
    try:
        entries = active_contributions(LINE_WORK_POINT)
    except ContributionError:
        return None  # nothing composed: no offer to ask
    said: list[bool | None] = []
    for line in live:
        if line.for_line in there:
            continue  # an installation goes by the plan it installs
        answers = [
            ask(db, order.tenant_id, line.line_kind, line.catalogue_ref)
            for entry in entries
            if (ask := getattr(entry.target, "coverage_check", None))  # type: ignore[attr-defined]
        ]
        if True in answers:
            return True
        said.append(False if False in answers else None)
    return False if said and all(one is False for one in said) else None


def billed_first(db: Session, tenant_id: UUID, line: SalesOrderLine) -> bool:
    """Whether everyone who charges this line itself has made its first bill. One
    who cannot say counts as not yet."""
    return all(
        getattr(target, "first_billed", None) is not None
        and target.first_billed(db, tenant_id, line.id)
        for target in _billers(db, tenant_id, line)
    )


def billed_said(db: Session, tenant_id: UUID, line: SalesOrderLine) -> str:
    """Said on the line: who charges it when the order's invoice does not. A
    line nobody has taken yet stays open; it is never counted as charged."""
    billers = [] if line.status == "cancelled" else _billers(db, tenant_id, line)
    if not billers:
        return ""
    for target in billers:
        if target.state(db, tenant_id, line.id):
            if said := getattr(target, "said", None):
                return str(said(db, tenant_id, line.id))
            return str(getattr(target, "billed_words", "Billed with the subscription"))
    # A switched-off module that charges keeps its lines: invoiced here they
    # would be paid twice once it is on again. The line waits and says so.
    for entry in active_contributions(LINE_WORK_POINT):
        if entry.target in billers and (who := _held(entry)):  # type: ignore[attr-defined]
            return f"Not taken: {who.rstrip('.')}"
    for target in billers:
        why_not = getattr(target, "why_not", None)
        why = why_not(db, tenant_id, line.id) if why_not else ""
        if why:
            return f"Not taken: {why}"
    return NOT_TAKEN


def why_untaken(db: Session, tenant_id: UUID, line: SalesOrderLine) -> str:
    """Why whoever charges this line has left it; "": taken, waiting to be
    heard, or charged with the order."""
    said = billed_said(db, tenant_id, line)
    return said.removeprefix("Not taken: ") if said.startswith("Not taken: ") else ""


def heard_on(db: Session, tenant_id: UUID, line: SalesOrderLine) -> datetime | None:
    """The latest day a module that charges this line says it heard of it;
    None: none says."""
    found = [
        day
        for target in _billers(db, tenant_id, line)
        if (ask := getattr(target, "heard_on", None)) is not None
        and (day := ask(db, tenant_id, line.id)) is not None
    ]
    return max(found, default=None)


def plan_lines(lines: Sequence[SalesOrderLine]) -> list[SalesOrderLine]:
    """The plans an order sells, without those cancelled."""
    return [
        line for line in lines if line.line_kind == _PLAN and line.status != "cancelled"
    ]


def installs(
    lines: Sequence[SalesOrderLine], line: SalesOrderLine
) -> SalesOrderLine | None:
    """The plan line a line belongs to: itself for a plan; else the one it
    names, or the order's only plan. None: no plan, or staff still choose."""
    if line.line_kind == _PLAN:
        return line
    plans = plan_lines(lines)
    if line.for_line is not None:
        return next((p for p in plans if p.position == line.for_line), None)
    return plans[0] if len(plans) == 1 else None


def unchosen(lines: Sequence[SalesOrderLine]) -> list[int]:
    """The installation lines that could be for more than one plan."""
    if len(plan_lines(lines)) < 2:
        return []
    return [
        line.position
        for line in lines
        if line.line_kind == "installation"
        and line.status != "cancelled"
        and installs(lines, line) is None
    ]


def work_said(db: Session, tenant_id: UUID, lines: Sequence[SalesOrderLine]) -> str:
    """:func:`_delivered`, and the installations still waiting for a choice."""
    said = _delivered(db, tenant_id, lines)
    if waiting := unchosen(lines):
        numbers = ", ".join(str(position) for position in waiting)
        said = f"{said}. Choose the plan of installation line {numbers}"
    return said


def _line_state(
    db: Session, tenant_id: UUID, makers: tuple[Any, ...], line: SalesOrderLine
) -> str:
    """``done`` (handed over, or nothing to hand over), ``open``, or ``""``:
    nobody says how a line of this kind is delivered. Of a switched-off maker
    only "open" and "delivers" count: its "done" or "nothing" would end an
    order, and set off what follows, on the word of a module that is off."""
    said = set()
    for maker in makers:
        found = maker.target.state(db, tenant_id, line.id)
        if found and not (found == "done" and _held(maker)):
            said.add(found)
    if said:
        return "done" if said == {"done"} else "open"
    ways = set()
    for maker in makers:
        way = getattr(maker.target, "delivery", None)
        if way is not None:
            found = way(db, tenant_id, line.line_kind, line.catalogue_ref)
            if not (found == "nothing" and _held(maker)):
                ways.add(found)
    # somebody delivers it and has not taken it yet: open
    if "delivers" in ways:
        return "open"
    # a fee has nothing to deliver, unless a module takes it
    return "done" if "nothing" in ways or line.line_kind == _FEE else ""


def _states(
    db: Session, tenant_id: UUID, lines: Sequence[SalesOrderLine]
) -> list[tuple[SalesOrderLine, str]]:
    makers: tuple[Any, ...] = tuple(active_contributions(LINE_WORK_POINT))
    return [
        (line, _line_state(db, tenant_id, makers, line))
        for line in lines
        if line.status != "cancelled"
    ]


def delivered(db: Session, tenant_id: UUID, lines: Sequence[SalesOrderLine]) -> bool:
    """Every line's owner said so."""
    states = _states(db, tenant_id, lines)
    return bool(states) and all(state == "done" for _, state in states)


def _delivered(db: Session, tenant_id: UUID, lines: Sequence[SalesOrderLine]) -> str:
    """Derived, never typed. Delivered only when every line is."""
    states = _states(db, tenant_id, lines)
    if not any(state for _, state in states):
        return "Not tracked"
    done = sum(state == "done" for _, state in states)
    if done == len(states):
        return "Delivered"
    said = f"{done} of {len(states)} lines delivered"
    if unsaid := [str(line.position) for line, state in states if not state]:
        said += f"; line {', '.join(unsaid)} waits: nobody says how it is delivered"
    return said


def started(db: Session, tenant_id: UUID, line_id: UUID) -> bool:
    """Whether a module has begun on the line. One that cannot say has."""
    for entry in active_contributions(LINE_WORK_POINT):
        target: Any = entry.target  # type: ignore[attr-defined]
        begun = getattr(target, "started", None)
        if begun is not None:
            if begun(db, tenant_id, line_id):
                return True
        elif target.state(db, tenant_id, line_id):
            return True
    return False


def running(db: Session, tenant_id: UUID, line_id: UUID) -> str:
    """What of the line is running, in its maker's words; "": nothing."""
    said = []
    for entry in active_contributions(LINE_WORK_POINT):
        words = getattr(entry.target, "running", None)  # type: ignore[attr-defined]
        if words is not None and (found := words(db, tenant_id, line_id)):
            who = _held(entry)
            said.append(f"{found} ({who.rstrip('.')})" if who else found)
    return ", ".join(filter(None, said))


def running_shown(
    db: Session, tenant_id: UUID, line_id: UUID, holds: Callable[[str], bool]
) -> str:
    """:func:`running` for a reader of orders: a maker's words name its own
    record, so whoever lacks its ``running_right`` is only told "Running"."""
    said = []
    for entry in active_contributions(LINE_WORK_POINT):
        words = getattr(entry.target, "running", None)  # type: ignore[attr-defined]
        if words is None or not (found := words(db, tenant_id, line_id)):
            continue
        right = getattr(entry.target, "running_right", "")  # type: ignore[attr-defined]
        if right and not holds(right):
            found = "Running"
        elif who := _held(entry):
            found = f"{found} ({who.rstrip('.')})"
        said.append(found)
    return ", ".join(filter(None, said))


def end_on(ctx: ListContext, line_id: UUID, day: date, reason: str) -> bool:
    """End what runs on the line on ``day``, by its maker's own command and
    under the asker's own right there. False: nobody here can."""
    ended = False
    for entry in active_contributions(LINE_WORK_POINT):
        end = getattr(entry.target, "end_on", None)  # type: ignore[attr-defined]
        if end is not None and running(ctx.db, ctx.tenant_id, line_id):
            if who := _held(entry):
                raise ActionRefused(f"This line can't be ended here. {who}")
            end(ctx, line_id, day, reason)
            ended = True
    return ended


def _each_open_line(db: Session, order: Any, method: str) -> None:
    for line in (one for one in order.lines if one.status != "cancelled"):
        for entry in active_contributions(LINE_WORK_POINT):
            do = getattr(entry.target, method, None)  # type: ignore[attr-defined]
            if do is not None and not _held(entry):
                do(db, order.tenant_id, line.id)


def hold_lines(db: Session, order: Any) -> None:
    """The order waits for money again: whoever made something of a line and has
    not begun it holds it (``hold``, optional)."""
    _each_open_line(db, order, "hold")


def release_lines(db: Session, order: Any) -> None:
    """Paid again: what was held goes on (``release``, optional)."""
    _each_open_line(db, order, "release")


def _held(entry: object) -> str:
    """Who holds it where the maker is switched off: it is still asked what it
    has made, and nothing of it is changed."""
    return held_by(LINE_WORK_POINT, entry)


def let_go(ctx: ListContext, line_id: UUID, right: str) -> None:
    """In the cancel's own save: what was made of the line and not begun is
    ended by the module that made it. Its refusal refuses the cancel."""
    for entry in active_contributions(LINE_WORK_POINT):
        target: Any = entry.target  # type: ignore[attr-defined]
        end = getattr(target, "let_go", None)
        if end is None:
            continue
        if who := _held(entry):
            if target.state(ctx.db, ctx.tenant_id, line_id):
                raise ActionRefused(f"Something was made of this line. {who}")
            continue
        end(ctx, line_id, right)


__all__ = [
    "LINE_CANCELLED_EVENT",
    "LINE_SOLD_EVENT",
    "LINE_WORK_POINT",
    "PLAN_CHOSEN_EVENT",
    "installs",
    "plan_lines",
    "unchosen",
    "NOT_TAKEN",
    "ORDER_CANCELLED_EVENT",
    "billed_said",
    "heard_on",
    "bills_itself",
    "cancelled_total",
    "delivered",
    "left_total",
    "let_go",
    "net",
    "started",
    "work_said",
]


class _OpenOrders:
    """For ``customers.still_stands``: confirmed orders whose work is not done.
    An order nothing tracks cannot be said to be open."""

    label = "Orders not delivered"
    step = 10
    right = "sales.order.read"
    level = CLOSE_OPEN_ORDERS

    def ever_in(self, db: Session, tenant_id: UUID, account_id: UUID) -> bool:
        """An order that stands, or one money was ever booked for."""
        paid_for = select(OrderPayment.order_id).where(
            OrderPayment.tenant_id == tenant_id
        )
        found = select(SalesOrder.id).where(
            SalesOrder.tenant_id == tenant_id,
            SalesOrder.customer_ref == account_id,
            (SalesOrder.status != "cancelled") | SalesOrder.id.in_(paid_for),
        )
        return db.scalar(found.limit(1)) is not None

    def open_in(
        self, db: Session, tenant_id: UUID, account_id: UUID
    ) -> list[tuple[str, str, str]]:
        orders = db.scalars(
            select(SalesOrder)
            .where(
                SalesOrder.tenant_id == tenant_id,
                SalesOrder.customer_ref == account_id,
                SalesOrder.status == "confirmed",
                SalesOrder.fulfilled_at.is_(None),
            )
            .order_by(SalesOrder.number)
        )
        said = ((order, _delivered(db, tenant_id, order.lines)) for order in orders)
        return [
            (f"Order {order.number}: {words}", "order", str(order.id))
            for order, words in said
            if words not in ("Delivered", "Not tracked")
        ]


OPEN_ORDERS: Final = _OpenOrders()


class _Quotes:
    """For ``customers.ever_had``: a quote for the account or for its person's
    lead, such as the right order staff are writing. The quote of a choice by
    link whose order ended is that road's own and does not count."""

    label = "Quotes"

    def ever_in(self, db: Session, tenant_id: UUID, account_id: UUID) -> bool:
        from dotmac_customers import accounts_seen

        seen = accounts_seen(tenant_id).subquery()
        theirs = (
            select(Lead.id)
            .join(
                seen,
                (seen.c.tenant_id == Lead.tenant_id)
                & (seen.c.party_id == Lead.party_id),
            )
            .where(Lead.tenant_id == tenant_id, seen.c.id == account_id)
        )
        ended = select(SalesOrder.quote_id).where(
            SalesOrder.tenant_id == tenant_id,
            SalesOrder.status == "cancelled",
            SalesOrder.choice_unpaid_days.is_not(None),
            SalesOrder.quote_id.is_not(None),
        )
        found = select(Quote.id).where(
            Quote.tenant_id == tenant_id,
            (Quote.customer_id == account_id) | Quote.lead_id.in_(theirs),
            Quote.id.not_in(ended),
        )
        return db.scalar(found.limit(1)) is not None


QUOTES: Final = _Quotes()
