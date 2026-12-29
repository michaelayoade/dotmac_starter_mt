"""Bills and purchase orders know each other: a delivery held by a bill says
so, a return is credited, and a bill is met with its order's lines. Runs exactly
when payables and procurement both run. An application that knows more about
either binds its own, which stands."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from dotmac_kernel import record_actions
from dotmac_kernel.commands import Answer
from dotmac_kernel.lists import ListContext
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.money_checks import MoneyCheck, MoneyRow, register_money_checks
from dotmac_kernel.web_surfaces import INSTALLER
from dotmac_procurement import (
    ORDER_TABLES,
    Billed,
    PurchaseOrder,
    PurchaseOrderLine,
    VendorPerson,
    billing_facts,
    commitments,  # noqa: F401  wires the order's steps
    order_line_ids,
    order_standing_facts,
    order_suppliers,
    orders_in_status,
)
from dotmac_procurement.contracts import (
    PurchaseOrderStatus,
    VendorPersonStatus,
)
from dotmac_procurement.contracts import Refused as ReceiptRefused
from dotmac_procurement.portal_let_in import suppliers_of
from dotmac_procurement.ports import default_bill_ports, default_holders
from dotmac_procurement.receiving import receipt_facts
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_payables import contractor_portal
from dotmac_payables.contractor_invoice import install_supplier_people
from dotmac_payables.contracts import InvoiceStatus
from dotmac_payables.invoice_records import InvoiceWhat
from dotmac_payables.match import (
    BillableLine,
    OrderLineFacts,
    OrderStanding,
    billed_against,
    bills_naming,
    default_order_ports,
    default_order_standing,
    default_order_totals,
    held_lines,
    standing_on,
)
from dotmac_payables.models import SupplierInvoice, SupplierInvoiceLine
from dotmac_payables.records import SupplierAdvance, SupplierBill, advance_left
from dotmac_payables.returns import credit_from_return, void_return_credits

install_supplier_people(suppliers_of)


def _order_lines(
    db: Session, tenant_id: UUID, ids: Sequence[UUID]
) -> dict[UUID, OrderLineFacts]:
    return {
        line: OrderLineFacts(**facts)
        for line, facts in billing_facts(db, tenant_id, ids).items()
    }


def _order_lines_seen(
    db: Session, tenant_id: UUID, ids: Sequence[UUID]
) -> dict[UUID, OrderLineFacts]:
    return {
        line: OrderLineFacts(**facts)
        for line, facts in billing_facts(db, tenant_id, ids, lock=False).items()
    }


def _billable(
    db: Session, tenant_id: UUID, order_id: UUID | None, receipt_id: UUID | None
) -> list[BillableLine]:
    """What was delivered: of one receipt, or of the whole order."""
    wanted: dict[UUID, Decimal] = {}
    if receipt_id is not None:
        facts = receipt_facts(db, tenant_id=tenant_id, receipt_id=receipt_id)
        if facts is None:
            raise ReceiptRefused("The goods receipt is not accepted.")
        for line_id, quantity, _ in facts[1]:
            wanted[line_id] = wanted.get(line_id, Decimal(0)) + quantity
    lines = db.scalars(
        select(PurchaseOrderLine)
        .where(
            PurchaseOrderLine.tenant_id == tenant_id,
            PurchaseOrderLine.id.in_(wanted)
            if receipt_id is not None
            else PurchaseOrderLine.order_id == order_id,
        )
        .order_by(PurchaseOrderLine.line_number)
    )
    return [
        BillableLine(
            line.id,
            receipt_id,
            line.description,
            wanted.get(line.id, Decimal(line.quantity_received)),
            Decimal(line.unit_price),
        )
        for line in lines
    ]


def _standing(db: Session, tenant_id: UUID, order_id: UUID) -> OrderStanding | None:
    facts = order_standing_facts(db, tenant_id, order_id)
    return None if facts is None else OrderStanding(**facts)


def _totals(
    db: Session, tenant_id: UUID, order_id: UUID
) -> tuple[Decimal, Decimal] | None:
    lines = db.execute(
        select(PurchaseOrderLine.line_amount, PurchaseOrderLine.tax_amount).where(
            PurchaseOrderLine.tenant_id == tenant_id,
            PurchaseOrderLine.order_id == order_id,
        )
    ).all()
    without = sum((Decimal(x.line_amount) for x in lines), Decimal(0))
    with_tax = without + sum((Decimal(x.tax_amount) for x in lines), Decimal(0))
    return (without, with_tax) if with_tax > 0 else None


def _billed(db: Session, tenant_id: UUID, order_id: UUID) -> Billed:
    return Billed(*billed_against(db, tenant_id, order_id))


def _holders(db: Session, tenant_id: UUID, order_id: UUID) -> tuple[str, ...]:
    lines = order_line_ids(db, tenant_id, order_id)
    return (
        *standing_on(db, tenant_id, order_id, lines),
        *contractor_portal.papers_on(db, tenant_id, order_id),
    )


def _credit(ctx: Any, number: str, lines: Sequence[tuple[UUID, Decimal]]) -> None:
    credit_from_return(ctx, return_number=number, lines=lines)


def _uncredit(ctx: Any, number: str, right: str) -> list[tuple[Any, Any]]:
    return void_return_credits(ctx, return_number=number, right=right)


def _order_facts(
    db: Session, tenant_id: UUID, order_id: UUID
) -> contractor_portal.OrderFacts | None:
    order = db.get(PurchaseOrder, order_id)
    if order is None or order.tenant_id != tenant_id:
        return None
    ordered = accepted = Decimal(0)
    for line, received, price in db.execute(
        select(
            PurchaseOrderLine.line_amount,
            PurchaseOrderLine.quantity_received,
            PurchaseOrderLine.unit_price,
        ).where(
            PurchaseOrderLine.tenant_id == tenant_id,
            PurchaseOrderLine.order_id == order_id,
        )
    ):
        ordered += Decimal(line or 0)
        accepted += Decimal(received or 0) * Decimal(price or 0)
    return contractor_portal.OrderFacts(
        number=str(order.order_number),
        supplier=order.supplier_party_id,
        currency=str(order.currency_code),
        project=order.project_id,
        status=str(getattr(order.status, "value", order.status)),
        ordered=ordered,
        accepted=accepted,
    )


def _may_bill(db: Session, tenant_id: UUID, person_id: UUID, supplier: UUID) -> bool:
    """Active, let into the portal and ticked to bill; held until the save."""
    return (
        db.scalar(
            select(VendorPerson.id)
            .where(
                VendorPerson.tenant_id == tenant_id,
                VendorPerson.supplier_id == supplier,
                VendorPerson.person_id == person_id,
                VendorPerson.status == VendorPersonStatus.ACTIVE,
                VendorPerson.portal,
                VendorPerson.may_bill,
            )
            .with_for_update(read=True)
        )
        is not None
    )


contractor_portal.install_orders(
    contractor_portal.Orders(
        facts=_order_facts,
        rows=lambda order_id: {PurchaseOrder: [order_id]},
        may_bill=_may_bill,
    )
)


# ------------------------------------------ what already stands on a wrong order
# Listed, never changed: what was booked or paid before the order was asked.

_WRONG_ORDERS: Final = (
    PurchaseOrderStatus.DRAFT,
    PurchaseOrderStatus.PENDING_APPROVAL,
    PurchaseOrderStatus.CANCELLED,
)
_SOLVE: Final = "Approve the order, or take the bill or advance back."
_SOLVE_ADVANCE: Final = "Take it off the supplier's bill, or ask it back."


def _bills_on_wrong_orders(db: Session, tenant_id: UUID) -> tuple[MoneyRow, ...]:
    """Booked bills that still count; the amount is what names such an order."""
    amounts: dict[UUID, Decimal] = {}
    for line in held_lines(
        db,
        tenant_id,
        SupplierInvoiceLine.order_id.in_(orders_in_status(tenant_id, _WRONG_ORDERS)),
    ):
        amounts[line.invoice_id] = (
            amounts.get(line.invoice_id, Decimal(0))
            + line.line_amount
            + line.tax_amount
        )
    found = []
    for invoice_id, reference in db.execute(
        select(SupplierInvoice.id, SupplierInvoice.procurement_ref).where(
            SupplierInvoice.tenant_id == tenant_id,
            SupplierInvoice.id.in_(amounts),
            SupplierInvoice.status == InvoiceStatus.APPROVED,
        )
    ):
        kind, _, ident = str(reference or "").partition(":")
        if kind != "supplier_bill":
            continue
        bill = db.get(SupplierBill, UUID(ident))
        if bill is not None and bill.tenant_id == tenant_id:
            found.append(MoneyRow(str(bill.id), bill.created_at, amounts[invoice_id]))
    return tuple(sorted(found, key=lambda row: row.record))


def _advances_left(db: Session, tenant_id: UUID, *where: Any) -> list[Any]:
    """Paid advances with something left."""
    advances = db.scalars(
        select(SupplierAdvance)
        .where(
            SupplierAdvance.tenant_id == tenant_id,
            SupplierAdvance.status == "paid",
            *where,
        )
        .order_by(SupplierAdvance.number)
    )
    return [x for x in advances if advance_left(x) > 0]


def _listed(advances: Sequence[Any]) -> tuple[MoneyRow, ...]:
    return tuple(MoneyRow(str(x.id), x.created_at, advance_left(x)) for x in advances)


def _advances_on_wrong_orders(db: Session, tenant_id: UUID) -> tuple[MoneyRow, ...]:
    wrong = SupplierAdvance.purchase_order.in_(
        orders_in_status(tenant_id, _WRONG_ORDERS)
    )
    return _listed(_advances_left(db, tenant_id, wrong))


def _advances_of_another_order(db: Session, tenant_id: UUID) -> tuple[MoneyRow, ...]:
    """Old ones whose order was typed freely: its supplier or currency is not
    the advance's."""
    advances = _advances_left(
        db, tenant_id, SupplierAdvance.purchase_order.is_not(None)
    )
    orders = order_suppliers(db, tenant_id, {x.purchase_order for x in advances})
    return _listed(
        [
            x
            for x in advances
            if x.purchase_order in orders
            and (
                str(x.supplier) not in orders[x.purchase_order][0]
                or x.currency_code != orders[x.purchase_order][1]
            )
        ]
    )


def _advances_on_closed_orders(db: Session, tenant_id: UUID) -> tuple[MoneyRow, ...]:
    closed = SupplierAdvance.purchase_order.in_(
        orders_in_status(tenant_id, (PurchaseOrderStatus.CLOSED,))
    )
    return _listed(_advances_left(db, tenant_id, closed))


_ADVANCE_TABLES: Final = ("mod_payables.supplier_advances", *ORDER_TABLES)


CHECKS: Final = (
    MoneyCheck(
        "payables.bill_on_order_not_approved",
        2,
        "payables",
        "payables.supplier_bill.reverse",
        _SOLVE,
        rows=_bills_on_wrong_orders,
        tables=(
            "mod_payables.supplier_invoices",
            "mod_payables.supplier_invoice_lines",
            "mod_payables.credit_notes",
            "mod_payables.credit_note_reversals",
            "mod_payables.supplier_bills",
            *ORDER_TABLES,
        ),
        kind="payables.supplier_bill",
    ),
    MoneyCheck(
        "payables.advance_on_order_not_approved",
        2,
        "payables",
        "payables.supplier_advance.reverse",
        _SOLVE,
        rows=_advances_on_wrong_orders,
        tables=_ADVANCE_TABLES,
        kind="payables.supplier_advance",
    ),
    MoneyCheck(
        "payables.advance_of_another_order",
        2,
        "payables",
        "payables.supplier_advance.reverse",
        _SOLVE_ADVANCE,
        rows=_advances_of_another_order,
        tables=_ADVANCE_TABLES,
        kind="payables.supplier_advance",
    ),
    MoneyCheck(
        "payables.advance_left_on_closed_order",
        2,
        "payables",
        "payables.supplier_advance.reverse",
        _SOLVE_ADVANCE,
        rows=_advances_on_closed_orders,
        tables=_ADVANCE_TABLES,
        kind="payables.supplier_advance",
        # ordinary while the last bill is on its way
        informs=True,
    ),
)
register_money_checks(*CHECKS)


def _press(what: InvoiceWhat) -> tuple[Any, Any]:
    def run(
        ctx: ListContext,
        record_id: UUID,
        *,
        key: Any,
        reason: str = "",
        day: Any = None,
        values: Any = None,
    ) -> Answer:
        return contractor_portal.start(ctx, record_id, what, key, values)

    def why_not(ctx: ListContext, record_id: UUID, plain: Any) -> str | None:
        return contractor_portal.press_why_not(ctx, record_id, what) or plain()

    return run, why_not


for _code, _what in (
    ("hand_in_invoice", InvoiceWhat.INVOICE),
    ("ask_advance", InvoiceWhat.ADVANCE),
):
    _run, _why_not = _press(_what)
    record_actions.carried_by(
        PurchaseOrder,
        _code,
        _run,
        why_not=_why_not,
        audiences=(INSTALLER,),
        moves_value=False,
    )

default_bill_ports(bills_naming, _billed, _credit, _uncredit)
default_holders(_holders)
default_order_ports(_order_lines, _billable, _order_lines_seen)
default_order_totals(_totals)
default_order_standing(_standing)

module = ModuleManifest(
    code="payables_procurement",
    version="0.1.0",
    joins=("payables", "procurement"),
    effects=("none",),
)

__all__ = ["module"]
