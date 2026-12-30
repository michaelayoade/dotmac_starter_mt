"""What came of a return: what the order still waits for again. The supplier's
credit is followed in payables' list of credits, by the return's number."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Final
from uuid import UUID

from dotmac_kernel.lists import ListContext
from dotmac_kernel.records import EntriesSection, Entry
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import select

from dotmac_procurement.models import (
    GoodsReceiptLine,
    PurchaseOrderLine,
    ReturnStatus,
    SupplierReturn,
    SupplierReturnLine,
)


def still_waiting(returned: Decimal, ordered: Decimal, received: Decimal) -> Decimal:
    """Of what was sent back, how much the order has not received again."""
    return max(min(returned, ordered - received), Decimal(0))


def _followed(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    document = ctx.db.get(SupplierReturn, UUID(record_id))
    if (
        document is None
        or document.tenant_id != ctx.tenant_id
        or document.status != ReturnStatus.SENT
    ):
        return []
    rows = ctx.db.execute(
        select(SupplierReturnLine, PurchaseOrderLine)
        .join(GoodsReceiptLine, GoodsReceiptLine.id == SupplierReturnLine.receipt_line)
        .join(PurchaseOrderLine, PurchaseOrderLine.id == GoodsReceiptLine.order_line)
        .where(
            SupplierReturnLine.tenant_id == ctx.tenant_id,
            SupplierReturnLine.supplier_return == document.id,
        )
        .order_by(SupplierReturnLine.line)
        .limit(limit)
        .offset(offset)
    ).all()
    when = document.created_at or datetime.now(UTC)
    out = []
    for line, ordered in rows:
        waiting = still_waiting(
            line.returned, ordered.quantity_ordered, ordered.quantity_received
        )
        out.append(
            Entry(
                str(line.id),
                when,
                "",
                f"{ordered.description}: {waiting:f} of {line.returned:f} still to "
                "be replaced"
                if waiting
                else f"{ordered.description}: replaced",
                None,
                "warning" if waiting else "positive",
            )
        )
    return out


AFTER_RETURN: Final = EntriesSection(
    "after_return",
    LocalizedText("procurement.section.after_return", "After the return"),
    _followed,
    read="procurement.supplier_return.read",
)

__all__ = ["AFTER_RETURN", "still_waiting"]
