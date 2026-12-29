"""A contractor hands in their own invoice, or asks an advance, on their own
order (J47).

Off until the company turns it on, and only while supplier money leaves from
another application. What they hand in books nothing: a person here checks and
approves it as they approve a typed one. Whatever is closed to them answers like
a record that is not there, never with the reason.

What buying knows of an order comes through `install_orders`; without it there
is no press and no order to choose.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, Final
from uuid import UUID, uuid5

from dotmac_kernel.audit_record import signed_in_person
from dotmac_kernel.commands import DONE, REPEAT, Answer
from dotmac_kernel.datasets import STAFF
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ActionRefused, ListContext, SaidRefusal
from dotmac_kernel.models import Party
from dotmac_kernel.person_now import holders
from dotmac_kernel.record_files import record_files_road
from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve_value
from dotmac_kernel.transactions import conflict_savepoint
from dotmac_kernel.web_surfaces import INSTALLER, LocalizedText
from sqlalchemy import case, event, func, inspect, or_, select
from sqlalchemy.orm import Session

from dotmac_payables import contractor_work, match
from dotmac_payables.invoice_records import (
    RECORD_TYPE,
    ContractorInvoice,
    InvoiceStatus,
    InvoiceWhat,
)
from dotmac_payables.match import ADVANCE_STATES, BILL_STATES

HANDING_IN: Final[SettingSpec[bool]] = SettingSpec(
    domain=SettingDomain(match.AREA),
    key="contractors_hand_in",
    value_type=SettingValueType.boolean,
    default=False,
    label="Contractors hand in invoices and ask advances",
    description=(
        "Off: staff type contractors' invoices; contractors send nothing. On: "
        "everybody ticked 'May bill' can then send, and papers approved before "
        "stay unseen by the contractor."
    ),
)
MOST_AHEAD: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain(match.AREA),
    key="most_of_order_ahead_percent",
    value_type=SettingValueType.integer,
    default=100,
    min_value=0,
    max_value=100,
    label="Most of an order paid ahead (percent)",
    description="All advances of an order together, against its amount before tax.",
)
SPECS: Final = (HANDING_IN, MOST_AHEAD)
register_specs(list(SPECS))

_ORDER_READ: Final = "procurement.purchase_order.read"
#: The statuses of an order an invoice, or an advance, may be asked for on.
INVOICE_STATES: Final = ("approved", "partially_received", "received")
_GONE: Final = LocalizedText("payables.contractor.gone", "There is no such record.")
#: What the contractor writes; nobody else changes it on one they made.
_THEIRS: Final = (
    "supplier",
    "their_number",
    "billed_on",
    "due_on",
    "currency_code",
    "net",
    "tax",
    "what_for",
    "what",
    "project_id",
)


@dataclass(frozen=True)
class OrderFacts:
    number: str
    supplier: UUID | None
    currency: str
    project: UUID | None
    status: str
    #: Before tax.
    ordered: Decimal
    accepted: Decimal


@dataclass(frozen=True)
class Orders:
    facts: Callable[[Session, UUID, UUID], OrderFacts | None]
    #: ``{model: [id]}`` of the order, to be locked with the invoice.
    rows: Callable[[UUID], dict[type, list[UUID]]]
    #: Whether the person may bill for the supplier now; held until the save.
    may_bill: Callable[[Session, UUID, UUID, UUID], bool]


_ORDERS: list[Orders] = []


def install_orders(orders: Orders) -> None:
    _ORDERS[:] = [orders]


def facts_of(db: Session, tenant_id: UUID, order_id: UUID | None) -> OrderFacts | None:
    if order_id is None or not _ORDERS:
        return None
    return _ORDERS[0].facts(db, tenant_id, order_id)


def order_rows(order_id: UUID | None) -> dict[type, list[UUID]]:
    if order_id is None or not _ORDERS:
        return {}
    return _ORDERS[0].rows(order_id)


def switched_on(db: Session, tenant_id: UUID) -> bool:
    return bool(
        resolve_value(db, HANDING_IN.domain, HANDING_IN.key, tenant_id=tenant_id)
    ) and (contractor_work._sends_to(db, tenant_id) is not None)


def may_hand_in(
    db: Session, tenant_id: UUID, person_id: UUID, supplier: UUID | None
) -> bool:
    if supplier is None or not _ORDERS or not switched_on(db, tenant_id):
        return False
    on = db.scalar(
        select(Party.is_active).where(
            Party.tenant_id == tenant_id, Party.id == supplier
        )
    )
    return bool(on) and _ORDERS[0].may_bill(db, tenant_id, person_id, supplier)


# ------------------------------------------------------------------ the amounts


def _counted(what: InvoiceWhat) -> Any:
    """What one paper counts. A paid advance counts what finance says went out,
    tax withheld with it, so one given back no longer blocks."""
    counted: Any = ContractorInvoice.net
    if what == InvoiceWhat.ADVANCE:
        paid = func.coalesce(ContractorInvoice.paid, 0)
        withheld = func.coalesce(ContractorInvoice.withheld, 0)
        counted = case(
            (ContractorInvoice.answer == "paid", paid + withheld),
            else_=ContractorInvoice.net,
        )
    return counted


def _live(tenant_id: UUID, order_id: UUID | None, what: InvoiceWhat) -> tuple[Any, ...]:
    """The order's papers that stand: handed in or approved, and not refused by
    finance."""
    return (
        ContractorInvoice.tenant_id == tenant_id,
        ContractorInvoice.purchase_order_id == order_id,
        ContractorInvoice.what == what,
        ContractorInvoice.status.in_((InvoiceStatus.HANDED_IN, InvoiceStatus.APPROVED)),
        or_(
            ContractorInvoice.answer.is_(None),
            ContractorInvoice.answer != "refused",
        ),
    )


def _others(db: Session, row: ContractorInvoice, what: InvoiceWhat) -> Decimal:
    """Before tax, of the order's other live ones."""
    found = db.scalar(
        select(func.sum(_counted(what))).where(
            *_live(row.tenant_id, row.purchase_order_id, what),
            ContractorInvoice.id != row.id,
        )
    )
    return Decimal(found or 0)


def papers_on(db: Session, tenant_id: UUID, order_id: UUID) -> tuple[str, ...]:
    """The contractor's papers that hold the order's cancel; an advance given
    back in full holds nothing."""
    named: list[str] = []
    for what, word in (
        (InvoiceWhat.INVOICE, "contractor invoice"),
        (InvoiceWhat.ADVANCE, "contractor advance"),
    ):
        where = list(_live(tenant_id, order_id, what))
        if what == InvoiceWhat.ADVANCE:
            where.append(_counted(what) > 0)
        found = db.scalars(
            select(ContractorInvoice.their_number)
            .where(*where)
            .order_by(ContractorInvoice.their_number)
        )
        named.extend(f"{word} {number}" for number in found)
    return tuple(named)


def _most_ahead(db: Session, tenant_id: UUID, ordered: Decimal) -> Decimal:
    percent = resolve_value(db, MOST_AHEAD.domain, MOST_AHEAD.key, tenant_id=tenant_id)
    return ordered * Decimal(int(percent)) / Decimal(100)


def _figures(db: Session, row: ContractorInvoice, facts: OrderFacts) -> str:
    code = row.currency_code
    return (
        f"ordered {code} {facts.ordered:,.2f}, accepted {code} {facts.accepted:,.2f}, "
        f"invoiced before {code} {_others(db, row, InvoiceWhat.INVOICE):,.2f}, "
        f"paid ahead {code} {_others(db, row, InvoiceWhat.ADVANCE):,.2f}"
    )


def order_why(
    db: Session, row: ContractorInvoice, person_id: UUID | None, *, approving: bool
) -> str | None:
    """Why what it says of its order can't stand. The order's figures are told
    only to who may read the order."""
    advance = row.what == InvoiceWhat.ADVANCE
    if row.purchase_order_id is None:
        return "An advance needs an order." if advance else None
    facts = facts_of(db, row.tenant_id, row.purchase_order_id)
    if (
        facts is None
        or facts.supplier != row.supplier
        or facts.currency != row.currency_code
        # an invoice may be checked after its order is closed
        or facts.status not in (ADVANCE_STATES if advance else BILL_STATES)
    ):
        return "The order does not take this: it is closed, or not this paper's."
    staff = approving and person_id is not None
    told = staff and any(
        x.id == person_id for x in holders(db, row.tenant_id, _ORDER_READ)
    )
    figures = f" ({_figures(db, row, facts)})" if told else ""
    if advance:
        asked = _others(db, row, InvoiceWhat.ADVANCE) + row.net
        invoiced = _others(db, row, InvoiceWhat.INVOICE) + row.net
        if (
            asked > _most_ahead(db, row.tenant_id, facts.ordered)
            or invoiced > facts.ordered
        ):
            return f"It is more than may be paid ahead on this order{figures}."
        return None
    billed = _others(db, row, InvoiceWhat.INVOICE) + row.net
    if approving and billed > facts.accepted and not (row.over_reason or "").strip():
        return f"It is more than was accepted{figures}: say why."
    return None


# ------------------------------------------------------ the press on the order


def press_why_not(ctx: ListContext, order_id: UUID, what: InvoiceWhat) -> str | None:
    """None while this person may start one on this order."""
    facts = facts_of(ctx.db, ctx.tenant_id, order_id)
    states = ADVANCE_STATES if what == InvoiceWhat.ADVANCE else INVOICE_STATES
    if (
        ctx.audience != INSTALLER
        or facts is None
        or facts.status not in states
        or not may_hand_in(ctx.db, ctx.tenant_id, UUID(ctx.actor_id), facts.supplier)
    ):
        return _GONE.default
    return None


#: The advance's questions are named apart from the invoice's.
_ADVANCE_ANSWERS: Final = {
    "their_number": "advance_number",
    "billed_on": "asked_on",
    "net": "advance_net",
    "what_for": "advance_for",
}


def start(
    ctx: ListContext, order_id: UUID, what: InvoiceWhat, key: Any, values: Any
) -> Answer:
    """Their draft, for the contractor, currency and project of the order:
    nobody chooses a contractor. A press said twice makes one."""
    if press_why_not(ctx, order_id, what):
        raise ActionRefused(_GONE)
    facts = facts_of(ctx.db, ctx.tenant_id, order_id)
    assert facts is not None and facts.supplier is not None
    made = uuid5(order_id, str(key.value))
    now = datetime.now(UTC)
    if ctx.db.get(ContractorInvoice, made) is not None:
        return Answer(REPEAT, order_id, ctx.actor_id, now, facts.status)
    given = dict(values or {})
    if what == InvoiceWhat.ADVANCE:
        given = {name: given.get(said) for name, said in _ADVANCE_ANSWERS.items()}
    net = Decimal(str(given.get("net") or 0))
    tax = Decimal(str(given.get("tax") or 0))
    if net <= 0 or tax < 0:
        raise SaidRefusal("Say an amount above zero, and tax not below zero.")
    number = str(given.get("their_number") or "").strip()
    if not match.document_key(number):
        raise SaidRefusal("Say your own number for this paper.")
    billed_on = date.fromisoformat(str(given.get("billed_on") or ""))
    # a number here already refuses inside: nothing of the press is kept
    with conflict_savepoint(ctx.db):
        ctx.db.add(
            ContractorInvoice(
                id=made,
                tenant_id=ctx.tenant_id,
                supplier=facts.supplier,
                their_number=number[:120],
                billed_on=billed_on,
                due_on=billed_on,
                currency_code=facts.currency,
                net=net,
                tax=tax,
                what_for=str(given.get("what_for") or "").strip()[:500],
                project_id=facts.project,
                purchase_order_id=order_id,
                what=what,
                status=InvoiceStatus.DRAFT,
                from_portal=True,
                contractor_sees=True,
            )
        )
        ctx.db.flush()
    return Answer(DONE, order_id, ctx.actor_id, now, facts.status)


# ------------------------------------------- what holds on every road of theirs


def _changed(row: ContractorInvoice) -> bool:
    held = inspect(row).attrs
    return any(
        (history := held[name].history).has_changes()
        and list(history.added) != list(history.deleted)
        for name in _THEIRS
    )


@event.listens_for(Session, "before_flush")
def _whose_to_change(session: Session, context: object, instances: object) -> None:
    rows = [
        x for x in session.dirty if isinstance(x, ContractorInvoice) and _changed(x)
    ]
    if not rows:
        return
    person: Any = signed_in_person(session)
    if person is None:
        return  # a job, or what finance answers
    outsider = getattr(person, "audience", STAFF) not in (STAFF, None)
    with session.no_autoflush:
        for row in rows:
            if outsider:
                if not (
                    row.from_portal
                    and row.status == InvoiceStatus.DRAFT
                    and may_hand_in(session, row.tenant_id, person.id, row.supplier)
                ):
                    raise ConflictError(_GONE.default)
                if row.net <= 0 or (row.tax or 0) < 0:
                    raise ConflictError(
                        "Say an amount above zero, and tax not below zero."
                    )
            elif row.from_portal:
                raise ConflictError("The contractor made it: send it back to them.")


def their_file(ctx: ListContext, record_id: UUID, file_id: UUID, added: bool) -> None:
    """A file of theirs, added or taken back: only while they may still change
    the paper. Refusing here undoes the save. An added one is marked for their
    firm's portal, so a colleague reads what the paper carries; who added it
    alone takes it back."""
    row = ctx.db.get(ContractorInvoice, record_id, with_for_update=True)
    if (
        row is None
        or row.tenant_id != ctx.tenant_id
        or not row.from_portal
        or row.status != InvoiceStatus.DRAFT
        or not may_hand_in(ctx.db, ctx.tenant_id, UUID(ctx.actor_id), row.supplier)
    ):
        raise ConflictError(_GONE.default)
    road = record_files_road()
    if added and road is not None and road.mark is not None:
        # it opens only through the record, which only their firm's people see
        road.mark(ctx, RECORD_TYPE, record_id, file_id, frozenset({INSTALLER}))


def staff_file(ctx: ListContext, record_id: UUID, file_id: UUID, added: bool) -> None:
    """Staff put nothing on, and take nothing off, a paper the contractor made."""
    row = ctx.db.get(ContractorInvoice, record_id)
    if row is not None and row.from_portal:
        raise ConflictError("The contractor made it: send it back to them.")


__all__ = [
    "ADVANCE_STATES",
    "HANDING_IN",
    "INVOICE_STATES",
    "MOST_AHEAD",
    "SPECS",
    "OrderFacts",
    "Orders",
    "facts_of",
    "install_orders",
    "may_hand_in",
    "order_rows",
    "order_why",
    "papers_on",
    "press_why_not",
    "staff_file",
    "start",
    "switched_on",
    "their_file",
]
