"""What holds for a request or an order on every road that writes it: its totals
are its lines' and a stock item is counted in its own unit. That it is fixed after
draft is its steps' own rule."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from decimal import Decimal
from typing import Any
from uuid import UUID

from dotmac_kernel.audit_record import signed_in_person
from dotmac_kernel.money import Money, currency
from sqlalchemy import event, inspect, select
from sqlalchemy.orm import Session

from dotmac_procurement import ports, sources
from dotmac_procurement.contracts import (
    Refused,
)
from dotmac_procurement.models import (
    GoodsReceipt,
    GoodsReceiptLine,
    PurchaseOrder,
    PurchaseOrderLine,
    PurchaseRequisition,
    PurchaseRequisitionLine,
    SupplierApprovalProof,
    SupplierReturnLine,
)
from dotmac_procurement.supplier_rules import check_order, check_proof

#: The fields a change of which is checked and totalled.
_CONTENT: dict[type, tuple[str, ...]] = {
    PurchaseRequisition: (
        "requisition_number",
        "requested_on",
        "requester_ref",
        "justification",
        "currency_code",
    ),
    PurchaseRequisitionLine: (
        "description",
        "quantity",
        "unit",
        "estimated_unit_cost",
        "item_ref",
        "item_id",
        "requested_delivery_date",
    ),
    PurchaseOrder: (
        "order_number",
        "supplier_party_id",
        "supplier_ref",
        "ordered_on",
        "expected_delivery_date",
        "currency_code",
        "terms",
        "contract_id",
    ),
    PurchaseOrderLine: (
        "description",
        "quantity_ordered",
        "unit",
        "unit_price",
        "tax_amount",
        "item_ref",
        "item_id",
        "asset_category_id",
    ),
}
#: line -> (its record, the link, quantity, price, amount)
_LINES: dict[type, tuple[type, str, str, str, str]] = {
    PurchaseRequisitionLine: (
        PurchaseRequisition,
        "requisition_id",
        "quantity",
        "estimated_unit_cost",
        "estimated_total",
    ),
    PurchaseOrderLine: (
        PurchaseOrder,
        "order_id",
        "quantity_ordered",
        "unit_price",
        "line_amount",
    ),
}

_applying: ContextVar[bool] = ContextVar("dotmac_procurement_change", default=False)


@contextmanager
def applying_change() -> Iterator[None]:
    """An approved change order writes an order that left draft."""
    token = _applying.set(True)
    try:
        yield
    finally:
        _applying.reset(token)


def _changed(row: Any, names: tuple[str, ...]) -> bool:
    state = inspect(row)
    return any(state.attrs[name].history.has_changes() for name in names)


def _header(session: Session, model: type, record_id: UUID) -> Any:
    found = session.get(model, record_id)
    if found is None:
        found = next(
            (x for x in session.new if isinstance(x, model) and x.id == record_id),
            None,
        )
    if found is None:
        raise Refused("the record of this line was not found")
    return found


def _fill_header(session: Session, row: Any, new: bool) -> None:
    person: Any = signed_in_person(session) if new else None
    if person is not None:
        row.created_by_ref = row.created_by_ref or str(person.id)
        if isinstance(row, PurchaseRequisition):
            row.requester_ref = row.requester_ref or str(person.id)
    if isinstance(row, PurchaseOrder):
        if row.supplier_party_id and (new or _changed(row, ("supplier_party_id",))):
            if not row.supplier_ref or not new:
                row.supplier_ref = str(row.supplier_party_id)
        if not row.supplier_ref:
            raise Refused("choose the supplier")
        if new or any(
            _changed(row, (name,))
            for name in ("supplier_party_id", "contract_id", "ordered_on")
        ):
            check_order(session, row)


def _fill_line(session: Session, header: Any, row: Any) -> None:
    _, _, quantity, price, total = _LINES[type(row)]
    count = Decimal(getattr(row, quantity))
    if count <= 0 and not _applying.get():
        raise Refused("a line needs a quantity above zero")
    stock = ports.stock()
    item_id = ports.stock_item(row)
    if stock is not None and item_id is not None:
        unit = stock.unit_of(session, header.tenant_id, item_id)
        if unit is None:
            raise Refused("that item was not found")
        if row.unit and row.unit != unit:
            raise Refused(f"this item is counted in {unit}")
        row.unit = unit
    held = Money.of(Decimal(getattr(row, price)), currency(header.currency_code))
    setattr(row, total, held.multiply(count).amount)


def _total(session: Session, header: Any) -> None:
    model = (
        PurchaseRequisitionLine
        if isinstance(header, PurchaseRequisition)
        else PurchaseOrderLine
    )
    _, link, _, _, total = _LINES[model]
    stored = session.scalars(select(model).where(getattr(model, link) == header.id))
    lines = {id(x): x for x in stored}
    lines.update(
        (id(x), x)
        for x in session.new
        if isinstance(x, model) and getattr(x, link) == header.id
    )
    kept = [x for x in lines.values() if x not in session.deleted]
    amount = sum((Decimal(getattr(x, total) or 0) for x in kept), Decimal(0))
    if isinstance(header, PurchaseRequisition):
        header.total_estimated_amount = amount
        return
    tax = sum((Decimal(x.tax_amount or 0) for x in kept), Decimal(0))
    header.subtotal, header.tax_amount = amount, tax
    header.total_amount = amount + tax


def numbers_in(text: str | None) -> set[str]:
    parts = (text or "").replace(",", "\n").splitlines()
    return {part.strip() for part in parts if part.strip()}


def _what_of(session: Session, receipt_line: Any) -> Any:
    """What the received goods are: the order line's item, or its words."""
    ordered = session.get(PurchaseOrderLine, receipt_line.order_line)
    if ordered is None:
        return None
    return ports.stock_item(ordered) or ordered.item_ref or ordered.description


def refuse_serials_twice(session: Session, row: Any) -> None:
    """One serial of an item never stands on two receipts that count."""
    named = numbers_in(row.serial_numbers)
    if not named:
        return
    what = _what_of(session, row)
    others = session.scalars(
        select(GoodsReceiptLine)
        .join(GoodsReceipt, GoodsReceipt.id == GoodsReceiptLine.receipt)
        .where(
            GoodsReceiptLine.tenant_id == row.tenant_id,
            GoodsReceiptLine.id != row.id,
            GoodsReceiptLine.serial_numbers.is_not(None),
            GoodsReceipt.status.in_(("draft", "accepted")),
        )
    )
    for other in others:
        twice = named & numbers_in(other.serial_numbers)
        if twice and _what_of(session, other) == what:
            raise Refused(f"serial {sorted(twice)[0]} is on a receipt already")


def _from_stock(session: Session, row: Any) -> None:
    """A serial picked from stock is of the line's item and in the warehouse the
    goods came into; its number goes on the line."""
    source = session.get(GoodsReceiptLine, row.receipt_line)
    receipt = None if source is None else session.get(GoodsReceipt, source.receipt)
    ordered = (
        None if source is None else session.get(PurchaseOrderLine, source.order_line)
    )
    stock = ports.stock()
    number = None
    if stock is not None and receipt is not None and ordered is not None:
        item_id = ports.stock_item(ordered)
        if item_id is not None and receipt.warehouse_id is not None:
            number = stock.serial_number(
                session,
                row.tenant_id,
                row.serial_id,
                item_id=item_id,
                warehouse_id=receipt.warehouse_id,
            )
    if number is None:
        raise Refused("that serial is not of this item in this warehouse")
    named = numbers_in(row.serial_numbers)
    if number not in named:
        row.serial_numbers = "\n".join(sorted(named | {number}))


@event.listens_for(Session, "before_flush")
def _serials(session: Session, flush_context: object, instances: object) -> None:
    with session.no_autoflush:
        for row in (*session.new, *session.dirty):
            new = row in session.new
            if isinstance(row, GoodsReceiptLine):
                if new or _changed(row, ("serial_numbers", "order_line")):
                    refuse_serials_twice(session, row)
            elif isinstance(row, SupplierApprovalProof):
                if new or _changed(row, ("proof",)):
                    check_proof(session, row)
            elif isinstance(row, SupplierReturnLine) and row.serial_id is not None:
                if new or _changed(row, ("serial_id", "receipt_line")):
                    _from_stock(session, row)


@event.listens_for(Session, "before_flush")
def _drafts(session: Session, flush_context: object, instances: object) -> None:
    touched: dict[int, Any] = {}
    with session.no_autoflush:
        sources.fill(session)
        for row in (*session.new, *session.dirty, *session.deleted):
            names = _CONTENT.get(type(row))
            if names is None:
                continue
            new, gone = row in session.new, row in session.deleted
            if not (new or gone or _changed(row, names)):
                continue
            if type(row) in _LINES:
                model, link = _LINES[type(row)][:2]
                header = _header(session, model, getattr(row, link))
                if not gone:
                    _fill_line(session, header, row)
                touched[id(header)] = header
            elif not gone:
                _fill_header(session, row, new)
        for header in touched.values():
            _total(session, header)


__all__ = ["applying_change"]
