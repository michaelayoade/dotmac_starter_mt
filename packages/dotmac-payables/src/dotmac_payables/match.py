"""A bill meets its order and receipt, by quantity and by amount.

A bill line that names an order line is checked against what was ordered, what
was accepted on receipts and what other bills already hold, each with a
tolerance that is a setting. Buying is another module: the application binds its
facts with ``bind_orders``; a line naming an order line without it is refused.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from typing import Any, Final, Protocol
from uuid import UUID

from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_payables.contracts import (
    CreditNoteStatus,
    InvoiceStatus,
    Refused,
    RefusedAmount,
    RefusedConflict,
)
from dotmac_payables.models import (
    CreditNote,
    CreditNoteReversal,
    SupplierInvoice,
    SupplierInvoiceLine,
)
from dotmac_payables.records import (
    SupplierAdvance,
    SupplierBill,
    SupplierBillLine,
    SupplierCredit,
    SupplierCreditLine,
)

AREA: Final = "payables"

#: The states of an order a bill may be asked for or booked on; a late bill on
#: a closed order is ordinary.
BILL_STATES: Final = ("approved", "partially_received", "received", "closed")
#: The states of an order an advance may be asked for or paid on.
ADVANCE_STATES: Final = ("approved", "partially_received")
_NOT_TAKING: Final = {
    "draft": "is not approved yet",
    "pending_approval": "is not approved yet",
    "cancelled": "is cancelled",
    "received": "is received in full",
    "closed": "is closed",
}


def _percent(key: str, label: str) -> SettingSpec[int]:
    return SettingSpec(
        domain=SettingDomain(AREA),
        key=key,
        value_type=SettingValueType.integer,
        default=0,
        min_value=0,
        max_value=10,
        label=label,
        description=label,
    )


QUANTITY_TOLERANCE: Final = _percent(
    "quantity_tolerance_percent", "Billing above what came in (percent)"
)
PRICE_TOLERANCE: Final = _percent(
    "price_tolerance_percent", "Billing above the order price (percent)"
)
#: What happens to a bill above what was ordered and came in.
BILL_CEILING: Final[SettingSpec[str]] = SettingSpec(
    domain=SettingDomain(AREA),
    key="bill_ceiling",
    value_type=SettingValueType.string,
    default="warn",
    allowed={"show", "warn", "refuse"},
    label="A bill above its order: show, warn (needs an explanation) or refuse",
    description="Quantity and money are each compared, within the tolerances.",
)
ASSET_LINES: Final[SettingSpec[bool]] = SettingSpec(
    domain=SettingDomain(AREA),
    key="asset_lines",
    value_type=SettingValueType.boolean,
    default=False,
    label="A bill line without an order may buy an asset",
    description="Off: such a line cannot be booked as an asset.",
)
TELL_SUPPLIER: Final[SettingSpec[bool]] = SettingSpec(
    domain=SettingDomain(AREA),
    key="tell_supplier_paid",
    value_type=SettingValueType.boolean,
    default=False,
    label="Send the supplier the details of a payment",
    description="Off: nothing is sent when a payment is marked paid.",
)
SPECS: Final = (
    QUANTITY_TOLERANCE,
    PRICE_TOLERANCE,
    BILL_CEILING,
    ASSET_LINES,
    TELL_SUPPLIER,
)
register_specs(list(SPECS))


@dataclass(frozen=True, slots=True)
class OrderLineFacts:
    order_id: UUID
    #: Every way the order names its supplier.
    supplier_refs: tuple[str, ...]
    currency_code: str
    ordered: Decimal
    #: Accepted on receipts, less what went back.
    received: Decimal
    unit_price: Decimal
    #: The order's state.
    status: str
    #: Accepted receipts that took in this line.
    receipts: frozenset[UUID] = frozenset()
    #: Whether its goods become assets; None where buying does not say.
    makes_assets: bool | None = None


@dataclass(frozen=True)
class BillableLine:
    order_line_id: UUID
    receipt_id: UUID | None
    description: str
    #: Delivered and not yet on a booked bill.
    quantity: Decimal
    unit_price: Decimal


#: (db, tenant_id, order_id, receipt_id) -> what was delivered of one of them.
Billable = Callable[[Session, UUID, UUID | None, UUID | None], Sequence[BillableLine]]
_billable: Billable | None = None


def bind_billable(billable_lines: Billable | None) -> None:
    global _billable
    _billable = billable_lines


def billable(
    db: Session, tenant_id: UUID, *, order_id: UUID | None, receipt_id: UUID | None
) -> list[BillableLine]:
    """Less what booked bills hold already."""
    if _billable is None:
        raise Refused("buying is not installed: nothing to bill from")
    out = []
    for line in _billable(db, tenant_id, order_id, receipt_id):
        where = [SupplierInvoiceLine.order_line_id == line.order_line_id]
        if line.receipt_id is not None:
            where.append(SupplierInvoiceLine.receipt_id == line.receipt_id)
        held = held_lines(db, tenant_id, *where)
        left = line.quantity - sum((x.quantity for x in held), Decimal(0))
        if left > 0:
            out.append(replace(line, quantity=left))
    return out


#: (db, tenant_id, order line ids) -> facts by line; the lines stay locked.
Orders = Callable[[Session, UUID, Sequence[UUID]], dict[UUID, OrderLineFacts]]
_orders: Orders | None = None
#: The same facts with nothing locked: a look before stock is taken. None: the
#: look locks as ``_orders`` does.
_seen: Orders | None = None


def bind_orders(orders: Orders | None, seen: Orders | None = None) -> None:
    global _orders, _seen
    _orders, _seen = orders, seen


@dataclass(frozen=True, slots=True)
class OrderStanding:
    """What an advance is met with."""

    supplier_refs: tuple[str, ...]
    currency_code: str
    status: str


#: (db, tenant_id, order id) -> how the order stands; it stays locked.
Standing = Callable[[Session, UUID, UUID], OrderStanding | None]
_standing: Standing | None = None


def bind_order_standing(standing: Standing | None) -> None:
    global _standing
    _standing = standing


def default_order_standing(standing: Standing) -> None:
    if _standing is None:
        bind_order_standing(standing)


def check_advance(db: Session, tenant_id: UUID, advance: Any) -> None:
    """An advance on an order is paid only while the order takes one. An advance
    without an order is not asked."""
    if advance.purchase_order is None:
        return
    if _standing is None:
        raise Refused("buying is not installed: the order cannot be checked")
    order = _standing(db, tenant_id, advance.purchase_order)
    if order is None:
        raise Refused("the order of this advance was not found")
    if order.status not in ADVANCE_STATES:
        why = _NOT_TAKING.get(order.status, "does not take it")
        raise Refused(f"The order {why}: no advance is paid on it.")
    if str(advance.supplier) not in order.supplier_refs:
        raise RefusedConflict("the order is for another supplier")
    if advance.currency_code != order.currency_code:
        raise RefusedAmount("the advance and the order differ in currency")


def _wrong_order(facts: Mapping[UUID, OrderLineFacts]) -> str:
    for line_id in sorted(facts):
        status = facts[line_id].status
        if status not in BILL_STATES:
            why = _NOT_TAKING.get(status, "does not take a bill")
            return f"An order of this bill {why}."
    return ""


def why_not_billed(
    db: Session,
    tenant_id: UUID,
    order_line_ids: Sequence[UUID],
    seen: bool = False,
) -> str:
    """Why the orders of these lines take no bill now; empty while they do. The
    orders stay locked (lock the bill first), unless only ``seen``: what is then
    booked asks again under the lock."""
    if not order_line_ids:
        return ""
    if _orders is None:
        raise Refused("buying is not installed: the order cannot be checked")
    read = (_seen if seen else None) or _orders
    return _wrong_order(read(db, tenant_id, sorted(set(order_line_ids))))


#: (db, tenant_id, order line id, asset category id) -> the account such a
#: bill line is booked to; None where the line may say.
LineAccount = Callable[[Session, UUID, UUID | None, UUID | None], str | None]
_line_account: LineAccount | None = None


def bind_line_account(account: LineAccount | None) -> None:
    global _line_account
    _line_account = account


def line_account(
    db: Session, tenant_id: UUID, order_line: object, category: UUID | None
) -> str | None:
    if _line_account is None or not (order_line or category):
        return None
    line = UUID(str(order_line)) if order_line else None
    return _line_account(db, tenant_id, line, category)


@dataclass(frozen=True)
class BilledLine:
    """One booked bill line of an order line."""

    order_line_id: UUID
    price: Decimal
    quantity: Decimal
    #: Pieces of the order line billed before this line.
    before: Decimal
    receipt_id: UUID | None
    #: Company money for one unit of the bill's currency.
    rate: Decimal = Decimal(1)


@dataclass(frozen=True)
class CreditedLine:
    """A typed price credit's line and the bill line it names."""

    credit_line: UUID
    bill_line: Any
    #: Without tax; a price reduction.
    amount: Decimal
    #: Pieces of the order line billed by other bills.
    before: Decimal
    #: As ``credit`` answered for this line, when it was booked.
    ways: str = ""


@dataclass(frozen=True)
class Drafted:
    """A stock movement made ready before the command that books after itself."""

    #: ``first=`` of that command: what its ``then`` will run.
    calls: tuple[tuple[Any, Any], ...] = ()
    #: What the movement was worked out from; anything else after the locks is
    #: "try again".
    lines: tuple[Any, ...] = ()
    document_id: UUID | None = None


class PriceBooks(Protocol):
    """What a price does to stock and assets; the application's."""

    def gate(self, ctx: Any, what: str, record: Any, lines: Sequence[Any]) -> None:
        """Refuses, in words, before anything is booked, where the person
        lacks a right this will need. ``what`` is ``bill``, ``bill_reverse``,
        ``credit``, ``credit_reverse``, or ``bill_ask``: a bill handed in for
        approval, asked of that person for what the voter will not be."""

    def settle(
        self,
        ctx: Any,
        bill: Any,
        invoice_id: UUID,
        lines: Sequence[BilledLine],
        rate_part: Decimal,
        drafted: Drafted,
    ) -> str | None:
        """Clears "received, not billed" of what stock prices differ from how
        the goods came in, and of what the rate differs (``rate_part`` is the
        assets'); says what it could not."""

    def prepare(self, ctx: Any, day: date, lines: Sequence[BilledLine]) -> Drafted:
        """Before `settle`'s command: the stock movement as a draft."""

    def prepare_credit(
        self,
        ctx: Any,
        credit: Any,
        lines: Sequence[CreditedLine],
        rate: Decimal,
    ) -> Drafted:
        """Before `credit`'s command, at the rate the credit will take."""

    def undoing(
        self, ctx: Any, cause_id: UUID, reason: str, day: date
    ) -> tuple[tuple[Any, Any], ...]:
        """What `unsettle` and `uncredit` will run, for ``first=``."""

    def unsettle(self, ctx: Any, invoice_id: UUID, reason: str, day: date) -> None: ...

    def accounts(self, db: Session, tenant_id: UUID) -> tuple[str | None, str | None]:
        """ "Received, not billed" and the price difference account."""

    def credit(
        self,
        ctx: Any,
        credit: Any,
        lines: Sequence[CreditedLine],
        drafted: Drafted,
    ) -> Mapping[UUID, str]:
        """The same difference downwards, for stock and assets; by credit line,
        where asset pieces went."""

    def uncredit(
        self,
        ctx: Any,
        credit: Any,
        lines: Sequence[CreditedLine],
        reason: str,
        day: date,
    ) -> None: ...

    def returned(
        self, db: Session, tenant_id: UUID, return_number: str
    ) -> Mapping[UUID, Decimal]:
        """How many of each order line a return sent back."""

    def return_accounts(
        self, db: Session, tenant_id: UUID, return_number: str
    ) -> Mapping[UUID, str]:
        """By order line, the account the delivery sent back was booked on."""


_prices: PriceBooks | None = None


def bind_price_books(books: PriceBooks | None) -> None:
    global _prices
    _prices = books


def price_books() -> PriceBooks | None:
    return _prices


def invoice_of_bill(db: Session, tenant_id: UUID, bill_id: UUID) -> UUID | None:
    return db.scalar(
        select(SupplierInvoice.id).where(
            SupplierInvoice.tenant_id == tenant_id,
            SupplierInvoice.procurement_ref == f"supplier_bill:{bill_id}",
        )
    )


def billed_before(
    db: Session, tenant_id: UUID, order_line: UUID, invoice_id: UUID
) -> Decimal:
    held = held_lines(
        db,
        tenant_id,
        SupplierInvoiceLine.order_line_id == order_line,
        SupplierInvoiceLine.invoice_id != invoice_id,
    )
    # what a return took back and has its credit, drafted or booked, is billed
    # no longer: the goods are gone
    back = db.scalar(
        select(func.sum(SupplierCreditLine.credited))
        .join(SupplierCredit, SupplierCredit.id == SupplierCreditLine.credit)
        .join(SupplierBillLine, SupplierBillLine.id == SupplierCreditLine.bill_line)
        .where(
            SupplierCredit.tenant_id == tenant_id,
            SupplierCredit.status.in_(("draft", "booked")),
            SupplierCredit.return_number.is_not(None),
            SupplierBillLine.order_line == order_line,
        )
    )
    billed = sum((x.quantity for x in held), Decimal(0))
    return max(billed - Decimal(back or 0), Decimal(0))


def billed_parts(
    db: Session,
    tenant_id: UUID,
    order_line: UUID,
    before: Decimal,
    quantity: Decimal,
    order_price: Decimal,
) -> list[tuple[Decimal, Decimal]] | None:
    """The pieces after ``before`` where bills came first, as (how many,
    price): the billed price for those billed, the order's for the rest; None
    if none is billed."""
    held = sorted(
        held_lines(db, tenant_id, SupplierInvoiceLine.order_line_id == order_line),
        key=lambda x: (x.created_at, x.line_number),
    )
    end, start = before + quantity, Decimal(0)
    parts: list[tuple[Decimal, Decimal]] = []
    covered = Decimal(0)
    for line in held:
        part = max(min(start + line.quantity, end) - max(start, before), Decimal(0))
        if part:
            invoice = db.get(SupplierInvoice, line.invoice_id)
            assert invoice is not None
            parts.append((part, line.unit_price * invoice.exchange_rate))
            covered += part
        start += line.quantity
    if not covered:
        return None
    if quantity > covered:
        parts.append((quantity - covered, order_price))
    return parts


#: (db, tenant_id, order line ids) -> those for goods the store keeps. A read,
#: no locks.
Goods = Callable[[Session, UUID, Sequence[UUID]], frozenset[UUID]]
_goods: Goods | None = None


def bind_goods(goods: Goods | None) -> None:
    global _goods
    _goods = goods


def bound_goods() -> Goods | None:
    return _goods


#: (db, tenant_id, project id) -> the order lines of that project's orders.
ProjectLines = Callable[[Session, UUID, UUID], frozenset[UUID]]
_project_lines: ProjectLines | None = None


def bind_project_lines(lines: ProjectLines | None) -> None:
    global _project_lines
    _project_lines = lines


def bound_project_lines() -> ProjectLines | None:
    return _project_lines


#: (db, tenant_id, order id) -> the order's total without tax and with it.
OrderTotals = Callable[[Session, UUID, UUID], tuple[Decimal, Decimal] | None]
_order_totals: OrderTotals | None = None


def bind_order_totals(totals: OrderTotals | None) -> None:
    global _order_totals
    _order_totals = totals


def order_totals(
    db: Session, tenant_id: UUID, order_id: UUID
) -> tuple[Decimal, Decimal] | None:
    if _order_totals is None:
        return None
    return _order_totals(db, tenant_id, order_id)


def default_order_totals(totals: OrderTotals) -> None:
    if _order_totals is None:
        bind_order_totals(totals)


def default_order_ports(
    orders: Orders, billable_lines: Billable, seen: Orders | None = None
) -> None:
    """Orders as whoever makes them says, each only where nothing else is bound:
    what a link brings; an application that knows more binds its own."""
    if _orders is None:
        bind_orders(orders, seen)
    if _billable is None:
        bind_billable(billable_lines)


def require_bound() -> None:
    """At start: bills are not served without the orders they are met with."""
    if _orders is None:
        raise RuntimeError(
            "dotmac-payables: the application has not called bind_orders"
        )


def orders_of(
    db: Session, tenant_id: UUID, order_line_ids: Sequence[UUID]
) -> dict[UUID, UUID]:
    """The order each named order line belongs to."""
    if not order_line_ids:
        return {}
    if _orders is None:
        raise Refused("buying is not installed: the order cannot be checked")
    facts = _orders(db, tenant_id, sorted(set(order_line_ids)))
    return {line: found.order_id for line, found in facts.items()}


def may_make_assets(
    db: Session, tenant_id: UUID, order_line_ids: Sequence[UUID]
) -> bool:
    """Whether any of these order lines may be for goods that become assets:
    only a line buying says is none of that is none."""
    if not order_line_ids:
        return False
    if _orders is None:
        return True
    facts = _orders(db, tenant_id, sorted(set(order_line_ids)))
    return any(
        line not in facts or facts[line].makes_assets is not False
        for line in order_line_ids
    )


def order_prices(
    db: Session,
    tenant_id: UUID,
    order_line_ids: Sequence[UUID],
    seen: bool = False,
) -> dict[str, str]:
    """What the order asks today for each named line; ``seen``: nothing locked."""
    if not order_line_ids or _orders is None:
        return {}
    read = (_seen if seen else None) or _orders
    facts = read(db, tenant_id, sorted(set(order_line_ids)))
    return {str(line): str(found.unit_price) for line, found in facts.items()}


def moved_from_order(
    db: Session,
    tenant_id: UUID,
    handed: dict[str, str],
    billed: Sequence[tuple[UUID, Decimal]],
    seen: bool = False,
) -> list[tuple[Decimal, str]]:
    """``(billed price, order price)`` of the lines whose order price changed
    since ``handed`` and no longer agrees with what is billed."""
    today = order_prices(db, tenant_id, [line for line, _ in billed], seen)
    margin = resolve(db, PRICE_TOLERANCE, tenant_id=tenant_id)
    out = []
    for line, price in billed:
        now = today.get(str(line))
        if now is None or str(line) not in handed:
            continue
        if Decimal(now) != Decimal(handed[str(line)]) and abs(
            price - Decimal(now)
        ) * 100 > margin * Decimal(now):
            out.append((price, now))
    return out


def document_key(number: str) -> str:
    """One supplier number however it is typed."""
    return "".join(c for c in number.upper() if c.isalnum()) or number.strip().upper()


def _cancelled(db: Session, tenant_id: UUID) -> object:
    """Bills a credit note has taken back in full."""
    return (
        select(SupplierInvoice.id)
        .join(CreditNote, CreditNote.original_invoice_id == SupplierInvoice.id)
        .where(
            SupplierInvoice.tenant_id == tenant_id,
            CreditNote.tenant_id == tenant_id,
            CreditNote.status == CreditNoteStatus.APPROVED,
            # a credit that was reversed takes nothing back
            CreditNote.id.not_in(
                select(CreditNoteReversal.credit_note_id).where(
                    CreditNoteReversal.tenant_id == tenant_id
                )
            ),
        )
        .group_by(SupplierInvoice.id, SupplierInvoice.total_amount)
        .having(func.sum(CreditNote.total_amount) >= SupplierInvoice.total_amount)
    )


def held_lines(
    db: Session, tenant_id: UUID, *where: object
) -> list[SupplierInvoiceLine]:
    """Lines of the bills that count: not void and not taken back."""
    return list(
        db.scalars(
            select(SupplierInvoiceLine)
            .join(SupplierInvoice, SupplierInvoice.id == SupplierInvoiceLine.invoice_id)
            .where(
                SupplierInvoiceLine.tenant_id == tenant_id,
                SupplierInvoice.status != InvoiceStatus.VOID,
                SupplierInvoice.id.not_in(_cancelled(db, tenant_id)),
                *where,
            )
        )
    )


def _above_price(order: OrderLineFacts, prices: Sequence[Decimal], over: int) -> str:
    if any(price * 100 > order.unit_price * over for price in prices):
        return "the price is above the order"
    return ""


def _above_order(
    order: OrderLineFacts,
    quantity: Decimal,
    amount: Decimal,
    over_quantity: int,
    over_price: int,
) -> list[str]:
    """What the order's own figures are passed by, with this bill."""
    out = []
    if quantity * 100 > order.ordered * over_quantity:
        out.append("more is billed than was ordered")
    if amount * 100 > order.ordered * order.unit_price * over_price:
        out.append("more money is billed than the order holds")
    return out


def _above(ceiling: str, what: str, explanation: str) -> None:
    if ceiling == "refuse":
        raise RefusedAmount(what)
    if ceiling == "warn" and not explanation.strip():
        raise RefusedAmount(f"{what}: explain why on the bill")


def check_above_order(
    db: Session,
    tenant_id: UUID,
    billed: Sequence[tuple[UUID, Decimal, Decimal]],
    explanation: str,
    currency_code: str,
) -> None:
    """Asked when a bill is handed in, so that whoever can write the explanation
    hears of it (D-2118): what booking asks of the price, the ordered quantity
    and the money. ``billed``: (order line, quantity, price) of the bill."""
    if not billed or _orders is None:
        return
    facts = _orders(db, tenant_id, sorted({line for line, _, _ in billed}))
    ceiling = resolve(db, BILL_CEILING, tenant_id=tenant_id)
    over_quantity = 100 + resolve(db, QUANTITY_TOLERANCE, tenant_id=tenant_id)
    over_price = 100 + resolve(db, PRICE_TOLERANCE, tenant_id=tenant_id)
    for line_id in sorted(facts):
        order = facts[line_id]
        # booking says that the currencies differ; prices don't compare
        if order.currency_code != currency_code:
            continue
        here = [(many, price) for line, many, price in billed if line == line_id]
        held = held_lines(db, tenant_id, SupplierInvoiceLine.order_line_id == line_id)
        quantity = sum((x.quantity for x in held), Decimal(0))
        quantity += sum((many for many, _ in here), Decimal(0))
        amount = sum((x.line_amount for x in held), Decimal(0))
        amount += sum((many * price for many, price in here), Decimal(0))
        if why := _above_price(order, [price for _, price in here], over_price):
            _above(ceiling, why, explanation)
        for why in _above_order(order, quantity, amount, over_quantity, over_price):
            _above(ceiling, why, explanation)


def check_match(
    db: Session,
    *,
    tenant_id: UUID,
    invoice: SupplierInvoice,
    explanation: str = "",
    excess_approved: bool = False,
) -> None:
    mine = list(
        db.scalars(
            select(SupplierInvoiceLine).where(
                SupplierInvoiceLine.tenant_id == tenant_id,
                SupplierInvoiceLine.invoice_id == invoice.id,
                SupplierInvoiceLine.order_line_id.is_not(None),
            )
        )
    )
    if not mine:
        return
    if _orders is None:
        raise Refused("buying is not installed: the order cannot be checked")
    wanted = sorted({line.order_line_id for line in mine})
    facts = _orders(db, tenant_id, wanted)
    # first: no setting, explanation or approval gets past the order's state
    if why := _wrong_order(facts):
        raise Refused(why)
    ceiling = resolve(db, BILL_CEILING, tenant_id=tenant_id)
    over_quantity = 100 + resolve(db, QUANTITY_TOLERANCE, tenant_id=tenant_id)
    over_price = 100 + resolve(db, PRICE_TOLERANCE, tenant_id=tenant_id)
    for line_id in wanted:
        order = facts.get(line_id)
        if order is None:
            raise Refused("an order line of this bill was not found")
        if invoice.supplier_ref not in order.supplier_refs:
            raise RefusedConflict("the order is for another supplier")
        if invoice.currency_code != order.currency_code:
            raise RefusedAmount("the bill and the order differ in currency")
        here = [x for x in mine if x.order_line_id == line_id]
        if any(x.receipt_id and x.receipt_id not in order.receipts for x in here):
            raise RefusedConflict("the receipt named is not of this order line")
        if why := _above_price(order, [x.unit_price for x in here], over_price):
            _above(ceiling, why, explanation)
        held = held_lines(db, tenant_id, SupplierInvoiceLine.order_line_id == line_id)
        quantity = sum((x.quantity for x in held), Decimal(0))
        amount = sum((x.line_amount for x in held), Decimal(0))
        if quantity * 100 > order.received * over_quantity and not excess_approved:
            raise RefusedAmount(
                "more is billed than was received: this waits for approval"
            )
        for why in _above_order(order, quantity, amount, over_quantity, over_price):
            _above(ceiling, why, explanation)


def billed_against(
    db: Session, tenant_id: UUID, order_id: UUID
) -> tuple[dict[UUID, tuple[Decimal, Decimal]], Decimal]:
    """For buying: per order line the quantity and amount billed, and the total
    with tax. A change order never goes below these."""
    lines: dict[UUID, tuple[Decimal, Decimal]] = {}
    total = Decimal(0)
    for line in held_lines(db, tenant_id, SupplierInvoiceLine.order_id == order_id):
        quantity, amount = lines.get(line.order_line_id, (Decimal(0), Decimal(0)))
        lines[line.order_line_id] = (
            quantity + line.quantity,
            amount + line.line_amount,
        )
        total += line.line_amount + line.tax_amount
    paid_ahead = db.scalar(
        select(
            func.sum(SupplierAdvance.paid - func.coalesce(SupplierAdvance.refunded, 0))
        ).where(
            SupplierAdvance.tenant_id == tenant_id,
            SupplierAdvance.status == "paid",
            SupplierAdvance.purchase_order == order_id,
        )
    )
    return lines, max(total, Decimal(paid_ahead or 0))


def standing_on(
    db: Session, tenant_id: UUID, order_id: UUID, order_line_ids: Sequence[UUID]
) -> tuple[str, ...]:
    """For buying: the bills and advances that hold an order's cancel. A draft
    holds nothing: it is refused when it is asked for or booked."""
    booked = {
        line.invoice_id
        for line in held_lines(db, tenant_id, SupplierInvoiceLine.order_id == order_id)
    }
    bills = set(
        db.scalars(
            select(SupplierInvoice.number).where(
                SupplierInvoice.tenant_id == tenant_id,
                SupplierInvoice.id.in_(booked),
                SupplierInvoice.status == InvoiceStatus.APPROVED,
            )
        )
    )
    bills.update(
        db.scalars(
            select(SupplierBill.number)
            .join(SupplierBillLine, SupplierBillLine.bill == SupplierBill.id)
            .where(
                SupplierBill.tenant_id == tenant_id,
                SupplierBill.status == "waiting",
                SupplierBillLine.order_line.in_(order_line_ids),
            )
        )
    )
    advances = db.scalars(
        select(SupplierAdvance.number)
        .where(
            SupplierAdvance.tenant_id == tenant_id,
            SupplierAdvance.purchase_order == order_id,
            SupplierAdvance.status == "paid",
            SupplierAdvance.paid > func.coalesce(SupplierAdvance.refunded, 0),
        )
        .order_by(SupplierAdvance.number)
    )
    return (
        *(f"bill {number}" for number in sorted(bills)),
        *(f"advance {number}" for number in advances),
    )


def bills_naming(db: Session, tenant_id: UUID, receipt_id: UUID) -> list[str]:
    """For buying: approved bills that name a receipt, which holds it."""
    held = held_lines(db, tenant_id, SupplierInvoiceLine.receipt_id == receipt_id)
    ids = {line.invoice_id for line in held}
    return list(
        db.scalars(
            select(SupplierInvoice.number).where(
                SupplierInvoice.tenant_id == tenant_id,
                SupplierInvoice.id.in_(ids),
                SupplierInvoice.status == InvoiceStatus.APPROVED,
            )
        )
    )


__all__ = [
    "ADVANCE_STATES",
    "BILL_CEILING",
    "BILL_STATES",
    "PRICE_TOLERANCE",
    "QUANTITY_TOLERANCE",
    "SPECS",
    "OrderLineFacts",
    "OrderStanding",
    "billed_against",
    "bills_naming",
    "bind_order_standing",
    "bind_order_totals",
    "bind_orders",
    "check_advance",
    "check_match",
    "default_order_ports",
    "default_order_standing",
    "default_order_totals",
    "document_key",
    "order_totals",
    "orders_of",
    "require_bound",
    "standing_on",
    "why_not_billed",
]
