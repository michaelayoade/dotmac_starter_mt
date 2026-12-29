"""Asking the budget's keeper before a request or order goes on.

What is already promised and not yet in the books is counted once: open
requests that have no standing order, and the unbilled remainder of open
orders. Cancelling, closing or billing frees it. Lines are asked by the account
they name; a line naming none is not judged.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from dotmac_kernel.budgets import Asked, OverBudget, budget_left, check_budget
from dotmac_kernel.display import company_currency, company_day
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_procurement import ports
from dotmac_procurement.contracts import PurchaseOrderStatus, RequisitionStatus
from dotmac_procurement.models import (
    PurchaseOrder,
    PurchaseOrderLine,
    PurchaseRequisition,
    PurchaseRequisitionLine,
)

_REQUESTS = (
    RequisitionStatus.SUBMITTED,
    RequisitionStatus.BUDGET_VERIFIED,
    RequisitionStatus.APPROVED,
    RequisitionStatus.SOURCED,
)
_ORDERS = (
    PurchaseOrderStatus.PENDING_APPROVAL,
    PurchaseOrderStatus.APPROVED,
    PurchaseOrderStatus.PARTIALLY_RECEIVED,
    PurchaseOrderStatus.RECEIVED,
)


def _account(ref: str | None) -> UUID | None:
    try:
        return UUID(ref or "")
    except ValueError:
        return None


def _add(into: dict[UUID, Decimal], ref: str | None, amount: Decimal) -> None:
    account = _account(ref)
    if account is not None and amount > 0:
        into[account] = into.get(account, Decimal(0)) + amount


def reserved(
    db: Session,
    tenant_id: UUID,
    unit: str,
    *,
    skip_request: UUID | None = None,
    skip_order: UUID | None = None,
) -> dict[UUID, Decimal]:
    """By account: promised in ``unit`` and not yet billed."""
    held: dict[UUID, Decimal] = {}
    ordered = select(PurchaseOrder.source_requisition_id).where(
        PurchaseOrder.tenant_id == tenant_id,
        PurchaseOrder.source_requisition_id.is_not(None),
        PurchaseOrder.status.in_((*_ORDERS, PurchaseOrderStatus.CLOSED)),
    )
    where = [
        PurchaseRequisition.tenant_id == tenant_id,
        PurchaseRequisition.currency_code == unit,
        PurchaseRequisition.status.in_(_REQUESTS),
        PurchaseRequisition.id.not_in(ordered),
    ]
    if skip_request is not None:
        where.append(PurchaseRequisition.id != skip_request)
    for ref, amount in db.execute(
        select(
            PurchaseRequisitionLine.expense_ref,
            PurchaseRequisitionLine.estimated_total,
        )
        .join(
            PurchaseRequisition,
            PurchaseRequisition.id == PurchaseRequisitionLine.requisition_id,
        )
        .where(*where, PurchaseRequisitionLine.tenant_id == tenant_id)
    ):
        _add(held, ref, amount)
    orders = select(PurchaseOrder.id).where(
        PurchaseOrder.tenant_id == tenant_id,
        PurchaseOrder.currency_code == unit,
        PurchaseOrder.status.in_(_ORDERS),
    )
    if skip_order is not None:
        orders = orders.where(PurchaseOrder.id != skip_order)
    for order_id in db.scalars(orders).all():
        billed = ports.billed(db, tenant_id, order_id).lines
        for line in db.scalars(
            select(PurchaseOrderLine).where(
                PurchaseOrderLine.tenant_id == tenant_id,
                PurchaseOrderLine.order_id == order_id,
            )
        ):
            _, amount = billed.get(line.id, (Decimal(0), Decimal(0)))
            _add(held, line.expense_ref, line.line_amount - amount)
    return held


def _not_judged(
    db: Session, tenant_id: UUID, unit: str, refs: list[str | None]
) -> tuple[str, bool]:
    """What the budget is not asked about, and whether anything is left to ask."""
    if unit != company_currency(db, tenant_id):
        return "Not judged: another currency.", False
    unnamed = sum(1 for ref in refs if _account(ref) is None)
    if not unnamed:
        return "", True
    said = f"Not judged: {unnamed} of {len(refs)} lines name no account."
    return said, unnamed < len(refs)


def _said(
    db: Session,
    tenant_id: UUID,
    day: date,
    unit: str,
    lines: Iterable[tuple[str | None, Decimal]],
    holds: Callable[[str], bool] | None = None,
    **skip: UUID | None,
) -> str:
    """ "" when every line was asked and nothing is over; else what to warn,
    including what was not judged. Raises `OverBudget` where the budget's keeper
    is set to refuse."""
    lines = list(lines)
    note, any_judged = _not_judged(db, tenant_id, unit, [ref for ref, _ in lines])
    if not any_judged:
        return note
    asked: dict[UUID, Decimal] = {}
    for ref, amount in lines:
        _add(asked, ref, amount)
    others = reserved(db, tenant_id, unit, **skip)
    drawn = [
        Asked(day, amount, account)
        for held in (asked, others)
        for account, amount in held.items()
        if account in asked
    ]
    warning = check_budget(db, tenant_id, drawn)
    if holds is not None and not warning:
        rest = budget_left(db, tenant_id, drawn, holds)
        if rest is not None:
            warning = f"Within budget, {rest:.2f} left."
    return " ".join(x for x in (warning, note) if x)


def request_said(
    db: Session,
    request: Any,
    lines: Iterable[Any],
    holds: Callable[[str], bool] | None = None,
) -> str:
    return _said(
        db,
        request.tenant_id,
        company_day(db, request.tenant_id, datetime.now(UTC)),
        request.currency_code,
        [(x.expense_ref, x.estimated_total) for x in lines],
        holds,
        skip_request=request.id,
    )


def order_said(
    db: Session,
    order: Any,
    lines: Iterable[Any],
    holds: Callable[[str], bool] | None = None,
) -> str:
    return _said(
        db,
        order.tenant_id,
        company_day(db, order.tenant_id, datetime.now(UTC)),
        order.currency_code,
        [(x.expense_ref, x.line_amount) for x in lines],
        holds,
        skip_order=order.id,
        skip_request=order.source_requisition_id,
    )


def one_at_a_time(db: Session, tenant_id: UUID) -> None:
    """Two requests are not judged against the same money side by side."""
    if db.get_bind().dialect.name == "postgresql":
        db.execute(
            select(
                func.pg_advisory_xact_lock(
                    func.hashtextextended(f"procurement.budget:{tenant_id}", 0)
                )
            )
        )


# ------------------------------------------------------------ what a page shows


def _column(
    db: Session,
    tenant_id: UUID,
    ids: Iterable[UUID],
    model: Any,
    line: Any,
    parent: Any,
    said: Any,
    open_states: tuple[Any, ...],
    holds: Callable[[str], bool],
) -> dict[UUID, str]:
    out: dict[UUID, str] = {}
    for record in db.scalars(
        select(model).where(
            model.tenant_id == tenant_id,
            model.id.in_(list(ids)),
            model.status.in_(open_states),
        )
    ):
        lines = db.scalars(
            select(line).where(line.tenant_id == tenant_id, parent == record.id)
        ).all()
        try:
            found = said(db, record, lines, holds)
            # beside a "not judged" note, say what the rest was found to be
            if found.startswith("Not judged: ") and " lines name no " in found:
                unnamed, every = found.split()[2], found.split()[4]
                if unnamed != every:
                    found = f"Within budget for the other lines. {found}"
            out[record.id] = found or "Within budget"
        except OverBudget as refused:
            out[record.id] = str(refused)
    return out


def request_column(db: Session, scope: Any, ids: Any, viewer: Any) -> Any:
    return _column(
        db,
        scope.tenant_id,
        ids,
        PurchaseRequisition,
        PurchaseRequisitionLine,
        PurchaseRequisitionLine.requisition_id,
        request_said,
        (RequisitionStatus.DRAFT, *_REQUESTS[:2]),
        viewer.holds,
    )


def order_column(db: Session, scope: Any, ids: Any, viewer: Any) -> Any:
    return _column(
        db,
        scope.tenant_id,
        ids,
        PurchaseOrder,
        PurchaseOrderLine,
        PurchaseOrderLine.order_id,
        order_said,
        (PurchaseOrderStatus.DRAFT, PurchaseOrderStatus.PENDING_APPROVAL),
        viewer.holds,
    )


__all__ = [
    "one_at_a_time",
    "order_column",
    "order_said",
    "request_column",
    "request_said",
    "reserved",
]
