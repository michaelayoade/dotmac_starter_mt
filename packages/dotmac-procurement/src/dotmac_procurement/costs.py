"""What vendors' accepted work has cost a project.

Order lines that are no stock item: stock counts its own goods when they are
handed out. Each cost once: accepted work counts until the bill comes, then the
bill (payables' own entry) in its place, also when the amounts differ.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.lists import ListContext
from dotmac_kernel.money import DEFAULT_ROUNDING

from dotmac_procurement import ports
from dotmac_procurement.contracts import ReceiptStatus
from dotmac_procurement.models import (
    GoodsReceipt,
    GoodsReceiptLine,
    PurchaseOrder,
    PurchaseOrderLine,
)


class AcceptedWork:
    """An entry of ``projects.costs``."""

    label: Final = "Vendors' accepted work"
    right: Final = "procurement.purchase_order.read"

    def totals(self, ctx: ListContext, project_id: UUID) -> list[tuple[str, Decimal]]:
        rows = ctx.db.execute(
            sa.select(
                PurchaseOrder.currency_code,
                PurchaseOrder.id,
                PurchaseOrderLine.id,
                PurchaseOrderLine.unit_price,
                sa.func.sum(
                    GoodsReceiptLine.received
                    - sa.func.coalesce(GoodsReceiptLine.refused, 0)
                ),
            )
            .join(GoodsReceipt, GoodsReceipt.id == GoodsReceiptLine.receipt)
            .join(
                PurchaseOrderLine,
                PurchaseOrderLine.id == GoodsReceiptLine.order_line,
            )
            .join(PurchaseOrder, PurchaseOrder.id == PurchaseOrderLine.order_id)
            .where(
                PurchaseOrder.tenant_id == ctx.tenant_id,
                sa.func.coalesce(PurchaseOrderLine.project_id, PurchaseOrder.project_id)
                == project_id,
                PurchaseOrderLine.item_id.is_(None),
                GoodsReceipt.status == ReceiptStatus.ACCEPTED,
            )
            .group_by(
                PurchaseOrder.currency_code,
                PurchaseOrder.id,
                PurchaseOrderLine.id,
                PurchaseOrderLine.unit_price,
            )
        ).all()
        billed: dict[UUID, dict[UUID, tuple[Decimal, Decimal]]] = {}
        out: dict[str, Decimal] = {}
        for code, order_id, line_id, price, accepted in rows:
            if order_id not in billed:
                billed[order_id] = ports.billed(ctx.db, ctx.tenant_id, order_id).lines
            quantity, _ = billed[order_id].get(line_id, (Decimal(0), Decimal(0)))
            unbilled = max(Decimal(accepted or 0) - quantity, Decimal(0))
            if unbilled:
                out[str(code)] = out.get(str(code), Decimal(0)) + (
                    unbilled * price
                ).quantize(Decimal("0.01"), rounding=DEFAULT_ROUNDING)
        return sorted(out.items())
