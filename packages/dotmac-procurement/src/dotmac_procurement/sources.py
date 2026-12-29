"""A new record that names what it came from is filled from it.

A request to buy that names a material request takes what is short; an order
or a quote request that names a purchase request takes its lines; a goods
receipt takes what its order still waits for. The same save, whatever road made
the record.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from dotmac_kernel.settings_resolver import resolve
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from dotmac_procurement import ports
from dotmac_procurement.contracts import (
    PurchaseOrderStatus,
    Refused,
    RequisitionStatus,
)
from dotmac_procurement.models import (
    GoodsReceipt,
    GoodsReceiptLine,
    PurchaseOrder,
    PurchaseOrderLine,
    PurchaseRequisition,
    PurchaseRequisitionLine,
    SourcingEvent,
    SourcingEventLine,
)
from dotmac_procurement.settings import LOW_STOCK_ORDER_PERCENT

_own: ContextVar[bool] = ContextVar("dotmac_procurement_own_lines", default=False)

_GONE = (RequisitionStatus.REJECTED, RequisitionStatus.CANCELLED)
_BOUGHT = (
    PurchaseOrderStatus.APPROVED,
    PurchaseOrderStatus.PARTIALLY_RECEIVED,
    PurchaseOrderStatus.RECEIVED,
    PurchaseOrderStatus.CLOSED,
)
_RECEIVING = (PurchaseOrderStatus.APPROVED, PurchaseOrderStatus.PARTIALLY_RECEIVED)


@contextmanager
def own_lines() -> Iterator[None]:
    """For a command that brings its own lines."""
    token = _own.set(True)
    try:
        yield
    finally:
        _own.reset(token)


def _last_price(session: Session, row: Any, item_id: UUID) -> Decimal:
    """What the item was last bought at, in the request's currency; nought: no
    estimate, and a chosen quote says so."""
    found = session.scalar(
        select(PurchaseOrderLine.unit_price)
        .join(PurchaseOrder, PurchaseOrder.id == PurchaseOrderLine.order_id)
        .where(
            PurchaseOrderLine.tenant_id == row.tenant_id,
            PurchaseOrderLine.item_id == item_id,
            PurchaseOrder.currency_code == row.currency_code,
            PurchaseOrder.status.in_(_BOUGHT),
        )
        .order_by(PurchaseOrder.ordered_on.desc(), PurchaseOrder.created_at.desc())
        .limit(1)
    )
    return Decimal(found or 0)


def _from_material(session: Session, row: Any) -> None:
    twice = session.scalar(
        select(PurchaseRequisition.id)
        .where(
            PurchaseRequisition.tenant_id == row.tenant_id,
            PurchaseRequisition.material_request_id == row.material_request_id,
            PurchaseRequisition.status.not_in(_GONE),
            PurchaseRequisition.id != row.id,
        )
        .limit(1)
    )
    if twice is not None:
        raise Refused(
            "This material request has been asked to be bought already. "
            "Open that purchase request instead."
        )
    _asker, short = ports.shortage()(session, row.tenant_id, row.material_request_id)
    if not short:
        raise Refused(
            "The store has enough of everything on this request. "
            "Hand it out from the store instead."
        )
    session.add_all(
        PurchaseRequisitionLine(
            tenant_id=row.tenant_id,
            requisition_id=row.id,
            line_number=number,
            description=line.name[:500],
            quantity=line.quantity,
            unit=line.unit,
            estimated_unit_cost=_last_price(session, row, line.item_id),
            item_id=line.item_id,
            item_ref=line.name[:255],
        )
        for number, line in enumerate(short, start=1)
    )


#: A request still on its way to an order.
_WAITING = (
    RequisitionStatus.DRAFT,
    RequisitionStatus.SUBMITTED,
    RequisitionStatus.BUDGET_VERIFIED,
)


#: An order whose goods may still come.
_COMING = (
    PurchaseOrderStatus.DRAFT,
    PurchaseOrderStatus.PENDING_APPROVAL,
    PurchaseOrderStatus.APPROVED,
    PurchaseOrderStatus.PARTIALLY_RECEIVED,
)


def _on_order(session: Session, tenant_id: UUID, item_id: UUID) -> Decimal:
    """Ordered and not yet in. Orders name no warehouse, so all of them count:
    the narrower side for a level of one warehouse."""
    left = PurchaseOrderLine.quantity_ordered - PurchaseOrderLine.quantity_received
    found = session.scalar(
        select(func.sum(left))
        .join(PurchaseOrder, PurchaseOrder.id == PurchaseOrderLine.order_id)
        .where(
            PurchaseOrderLine.tenant_id == tenant_id,
            or_(
                PurchaseOrderLine.item_id == item_id,
                PurchaseOrderLine.item_ref == str(item_id),
            ),
            PurchaseOrder.status.in_(_COMING),
            left > 0,
        )
    )
    return Decimal(found or 0)


def _from_level(session: Session, row: Any) -> None:
    ordered = select(PurchaseOrder.id).where(
        PurchaseOrder.tenant_id == row.tenant_id,
        PurchaseOrder.source_requisition_id == PurchaseRequisition.id,
        PurchaseOrder.status != PurchaseOrderStatus.CANCELLED,
    )
    waiting = session.scalar(
        select(PurchaseRequisition.requisition_number)
        .where(
            PurchaseRequisition.tenant_id == row.tenant_id,
            PurchaseRequisition.stock_level_id == row.stock_level_id,
            or_(
                PurchaseRequisition.status.in_(_WAITING),
                # approved, and no order made from it yet
                and_(
                    PurchaseRequisition.status == RequisitionStatus.APPROVED,
                    ~ordered.exists(),
                ),
            ),
            PurchaseRequisition.id != row.id,
        )
        .limit(1)
    )
    if waiting is not None:
        raise Refused(
            f"{waiting} already asks for this low stock. Open that request instead."
        )
    percent = resolve(session, LOW_STOCK_ORDER_PERCENT, tenant_id=row.tenant_id)
    line = ports.level_short()(session, row.tenant_id, row.stock_level_id, percent)
    coming = _on_order(session, row.tenant_id, line.item_id)
    if line.quantity <= coming:
        raise Refused(
            f"{coming.normalize():f} {line.unit} already ordered, so there is "
            "nothing more to buy. Wait for the delivery."
        )
    session.add(
        PurchaseRequisitionLine(
            tenant_id=row.tenant_id,
            requisition_id=row.id,
            line_number=1,
            description=line.name[:500],
            quantity=line.quantity - coming,
            unit=line.unit,
            estimated_unit_cost=_last_price(session, row, line.item_id),
            item_id=line.item_id,
            item_ref=line.name[:255],
        )
    )


def _from_request(session: Session, row: Any) -> None:
    request = session.get(PurchaseRequisition, row.source_requisition_id)
    if request is None or request.tenant_id != row.tenant_id:
        raise Refused("That purchase request is not there. Choose another.")
    if request.status != RequisitionStatus.APPROVED:
        raise Refused("The purchase request is not approved. Have it approved first.")
    if row.currency_code != request.currency_code:
        raise Refused("The order is in the request's currency. Choose that currency.")
    lines = session.scalars(
        select(PurchaseRequisitionLine)
        .where(
            PurchaseRequisitionLine.tenant_id == row.tenant_id,
            PurchaseRequisitionLine.requisition_id == request.id,
        )
        .order_by(PurchaseRequisitionLine.line_number)
    ).all()
    session.add_all(
        PurchaseOrderLine(
            tenant_id=row.tenant_id,
            order_id=row.id,
            line_number=line.line_number,
            description=line.description,
            quantity_ordered=line.quantity,
            quantity_received=Decimal(0),
            unit=line.unit,
            unit_price=line.estimated_unit_cost,
            tax_amount=Decimal(0),
            item_id=line.item_id,
            item_ref=line.item_ref,
        )
        for line in lines
    )


def _from_request_for_quotes(session: Session, row: Any) -> None:
    request = session.get(PurchaseRequisition, row.source_requisition_id)
    if request is None or request.tenant_id != row.tenant_id:
        raise Refused("That purchase request is not there. Choose another.")
    if request.status != RequisitionStatus.APPROVED:
        raise Refused("The purchase request is not approved. Have it approved first.")
    if row.currency_code != request.currency_code:
        raise Refused(
            "Quotes are asked in the request's currency. Choose that currency."
        )
    lines = session.scalars(
        select(PurchaseRequisitionLine)
        .where(
            PurchaseRequisitionLine.tenant_id == row.tenant_id,
            PurchaseRequisitionLine.requisition_id == request.id,
        )
        .order_by(PurchaseRequisitionLine.line_number)
    ).all()
    session.add_all(
        SourcingEventLine(
            tenant_id=row.tenant_id,
            event_id=row.id,
            line_number=line.line_number,
            description=line.description,
            quantity=line.quantity,
            unit=line.unit,
            source_requisition_line_id=line.id,
            item_id=line.item_id,
            item_ref=line.item_ref,
            target_unit_cost=line.estimated_unit_cost or None,
            requested_delivery_date=line.requested_delivery_date,
        )
        for line in lines
    )
    row.estimated_amount = sum(
        (x.quantity * x.estimated_unit_cost for x in lines), Decimal(0)
    )


def carry_project(session: Session, row: Any) -> None:
    """An order or a request for quotes made from a purchase request is for
    its project, unless it names one of its own."""
    if row.project_id is not None or row.source_requisition_id is None:
        return
    request = session.get(PurchaseRequisition, row.source_requisition_id)
    if request is None or request.tenant_id != row.tenant_id:
        return  # the lines' source says so
    row.project_id, row.project_name = request.project_id, request.project_name


def _from_order(session: Session, row: Any) -> None:
    order = session.get(PurchaseOrder, row.purchase_order)
    if order is None or order.tenant_id != row.tenant_id:
        return  # the receipt's own checks say so
    if order.status not in _RECEIVING:
        return
    lines = session.scalars(
        select(PurchaseOrderLine)
        .where(
            PurchaseOrderLine.tenant_id == row.tenant_id,
            PurchaseOrderLine.order_id == order.id,
        )
        .order_by(PurchaseOrderLine.line_number)
    ).all()
    waiting = [
        (line.id, Decimal(line.quantity_ordered) - Decimal(line.quantity_received))
        for line in lines
    ]
    session.add_all(
        GoodsReceiptLine(
            tenant_id=row.tenant_id,
            receipt=row.id,
            line=number,
            order_line=line_id,
            received=left,
        )
        for number, (line_id, left) in enumerate(
            (x for x in waiting if x[1] > 0), start=1
        )
    )


def fill(session: Session) -> None:
    """Before the lines are totalled; a line typed in the same save stands."""
    if _own.get():
        return
    typed = {
        getattr(x, name)
        for x in session.new
        for model, name in (
            (PurchaseRequisitionLine, "requisition_id"),
            (PurchaseOrderLine, "order_id"),
            (GoodsReceiptLine, "receipt"),
            (SourcingEventLine, "event_id"),
        )
        if isinstance(x, model)
    }
    for row in list(session.new):
        if isinstance(row, (PurchaseOrder, SourcingEvent)):
            carry_project(session, row)
        source: Any = None
        if isinstance(row, PurchaseRequisition) and row.material_request_id:
            source = _from_material
        elif isinstance(row, PurchaseRequisition) and row.stock_level_id:
            source = _from_level
        elif isinstance(row, PurchaseOrder) and row.source_requisition_id:
            source = _from_request
        elif isinstance(row, GoodsReceipt) and row.purchase_order:
            source = _from_order
        elif isinstance(row, SourcingEvent) and row.source_requisition_id:
            source = _from_request_for_quotes
        if source is None:
            continue
        row.id = row.id or uuid4()
        if row.id not in typed:
            source(session, row)


__all__ = ["fill", "own_lines"]
