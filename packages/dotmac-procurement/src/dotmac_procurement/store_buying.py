"""A draft purchase request for something another application asked its store
to buy (``inventory.purchase_drafts``). Only a draft: the buyer gives price and
currency and submits it. Nothing is budgeted or ordered."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.audit_record import record_type, running_job
from dotmac_kernel.display import company_currency, company_day
from sqlalchemy import select

from dotmac_procurement.contracts import (
    ORDERS_STILL_COMING,
    PurchaseOrderStatus,
    RequisitionStatus,
)
from dotmac_procurement.models import (
    PurchaseOrder,
    PurchaseOrderLine,
    PurchaseRequisition,
    PurchaseRequisitionLine,
)
from dotmac_procurement.sources import _last_price


def why_of(db: Any, tenant_id: UUID, record_id: UUID, step: str) -> str:
    """The reason a person gave when they did ``step``, from the history."""
    details = db.scalar(
        select(AuditEvent.details)
        .where(
            AuditEvent.tenant_id == tenant_id,
            AuditEvent.entity_type == record_type(PurchaseRequisition.__table__),
            AuditEvent.entity_id == str(record_id),
            AuditEvent.action == f"procurement.purchase_request.{step}",
        )
        .order_by(AuditEvent.occurred_at.desc())
        .limit(1)
    )
    return str((details or {}).get("reason") or "")


class StoreBuying:
    def make(
        self,
        db: Any,
        tenant_id: UUID,
        record_id: UUID,
        *,
        lines: Sequence[tuple[UUID, UUID | None, str, Decimal, str]],
        project_id: UUID | None,
        urgency: str,
        requester_ref: str,
        justification: str,
    ) -> str:
        """The request under ``record_id`` and its number; a second call finds
        the first. ``lines`` are ``(line id, item or None, name, quantity,
        unit)``."""
        found = db.get(PurchaseRequisition, record_id)
        if found is not None:
            return str(found.requisition_number)
        row = PurchaseRequisition(
            id=record_id,
            tenant_id=tenant_id,
            requested_on=company_day(db, tenant_id, datetime.now(UTC)),
            requester_ref=requester_ref,
            created_by_ref=running_job() or "",
            currency_code=company_currency(db, tenant_id),
            urgency=urgency,
            justification=justification,
            project_id=project_id,
        )
        db.add(row)
        db.add_all(
            PurchaseRequisitionLine(
                id=line_id,
                tenant_id=tenant_id,
                requisition_id=record_id,
                line_number=number,
                description=name[:500],
                quantity=quantity,
                unit=unit,
                estimated_unit_cost=Decimal(0)
                if item_id is None
                else _last_price(db, row, item_id),
                item_id=item_id,
                item_ref=None if item_id is None else name[:255],
            )
            for number, (line_id, item_id, name, quantity, unit) in enumerate(
                lines, start=1
            )
        )
        db.flush()
        return str(row.requisition_number)

    def standing(
        self, db: Any, tenant_id: UUID, record_id: UUID
    ) -> dict[str, Any] | None:
        """Where the request and the orders made from it stand: the state, the
        reason it ended with, the earliest expected day, what was received and
        what running orders still expect, both by the request's line id,
        whether anything at all is still coming, and the ids of its lines that
        are on no order yet. None: it is not there."""
        row = db.get(PurchaseRequisition, record_id)
        if row is None or row.tenant_id != tenant_id:
            return None
        orders = db.scalars(
            select(PurchaseOrder).where(
                PurchaseOrder.tenant_id == tenant_id,
                PurchaseOrder.source_requisition_id == record_id,
                PurchaseOrder.status != PurchaseOrderStatus.CANCELLED,
            )
        ).all()
        asked = {
            (x.line_number, x.item_id, x.unit): x.id
            for x in db.scalars(
                select(PurchaseRequisitionLine).where(
                    PurchaseRequisitionLine.tenant_id == tenant_id,
                    PurchaseRequisitionLine.requisition_id == record_id,
                )
            )
        }
        received: dict[UUID, Decimal] = {}
        expected: dict[UUID, Decimal] = {}
        running = {x.id for x in orders if x.status in ORDERS_STILL_COMING}
        coming = False
        on_order: set[int] = set()
        for line in db.scalars(
            select(PurchaseOrderLine).where(
                PurchaseOrderLine.tenant_id == tenant_id,
                PurchaseOrderLine.order_id.in_([x.id for x in orders]),
            )
        ):
            # an order's line counts only where it is still that line
            found = asked.get((line.line_number, line.item_id, line.unit))
            open_ = Decimal(0)
            if line.order_id in running:
                open_ = max(line.quantity_ordered - line.quantity_received, Decimal(0))
            coming = coming or open_ > 0
            on_order.add(line.line_number)
            if found is not None:
                received[found] = received.get(found, Decimal(0)) + Decimal(
                    line.quantity_received
                )
                expected[found] = expected.get(found, Decimal(0)) + open_
        state, reason = "taken", ""
        ended = {
            RequisitionStatus.REJECTED: "reject",
            RequisitionStatus.CANCELLED: "cancel",
        }.get(row.status)
        if ended and not orders:
            state = "refused"
            reason = (
                why_of(db, tenant_id, record_id, ended)
                or "The buyers did not go on with it."
            )
        elif orders or row.status in (
            RequisitionStatus.APPROVED,
            RequisitionStatus.SOURCED,
        ):
            state = "approved"
        days = [x.expected_delivery_date for x in orders if x.expected_delivery_date]
        return {
            "state": state,
            # nobody has done anything with it yet
            "draft": row.status == RequisitionStatus.DRAFT and not orders,
            "ordered": bool(orders),
            "reason": reason,
            "number": str(row.requisition_number),
            "expected_on": min(days, default=None),
            "received": received,
            "expected": expected,
            "coming": coming,
            # lines of the request no order carries yet; a cancelled request
            # orders no more
            "unordered": set()
            if row.status == RequisitionStatus.CANCELLED
            else {
                line_id
                for (number, _, _), line_id in asked.items()
                if number not in on_order
            },
        }

    def changed_since(
        self, db: Any, tenant_id: UUID, record_id: UUID, moment: datetime
    ) -> bool:
        """Whether the request, an order of it or an order's line changed after
        ``moment``; a request that is gone has."""
        row = db.get(PurchaseRequisition, record_id)
        if row is None or row.updated_at > moment:
            return True
        orders = db.scalars(
            select(PurchaseOrder).where(
                PurchaseOrder.tenant_id == tenant_id,
                PurchaseOrder.source_requisition_id == record_id,
            )
        ).all()
        if any(x.updated_at > moment for x in orders):
            return True
        return bool(
            db.scalar(
                select(PurchaseOrderLine.id)
                .where(
                    PurchaseOrderLine.tenant_id == tenant_id,
                    PurchaseOrderLine.order_id.in_([x.id for x in orders]),
                    PurchaseOrderLine.updated_at > moment,
                )
                .limit(1)
            )
        )

    def note(self, db: Any, tenant_id: UUID, record_id: UUID, words: str) -> None:
        row = db.get(PurchaseRequisition, record_id, with_for_update=True)
        if row is None or row.tenant_id != tenant_id:
            return
        # not the justification: an approver signs that
        if words not in (row.other_says or ""):
            row.other_says = f"{row.other_says or ''}\n{words}".strip()


__all__ = ["StoreBuying"]
