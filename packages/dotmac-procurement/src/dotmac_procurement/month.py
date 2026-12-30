"""What buying says is still open before a month closes."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Final
from uuid import UUID

from dotmac_kernel.contributions import Partner
from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, register_specs
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_procurement import ports
from dotmac_procurement.contracts import ReceiptStatus
from dotmac_procurement.models import (
    GoodsReceipt,
    GoodsReceiptLine,
    PurchaseOrder,
    PurchaseOrderLine,
)
from dotmac_procurement.settings import AREA

MONTH_UNBILLED: Final[SettingSpec[str]] = SettingSpec(
    domain=SettingDomain(AREA),
    key="month_received_not_billed",
    value_type=SettingValueType.string,
    default="warn",
    label="Goods received before the month and not billed, at month close",
    description="nothing, warn, or block: the month does not close without it.",
    allowed={"nothing", "warn", "block"},
)
register_specs([MONTH_UNBILLED])


class _Unbilled:
    code = "procurement_unbilled"
    label = "Received but not billed for longer than the month"
    right = "procurement.purchase_order.read"
    level = MONTH_UNBILLED

    def open_in(
        self, db: Session, tenant_id: UUID, first: date, last: date
    ) -> list[tuple[str, str, str]]:
        """Order lines of which more was in before the month began than bills
        hold. What went back no longer counts. Nothing is said where no module
        takes bills."""
        if not ports.bills_known():
            return []
        old = (
            select(GoodsReceiptLine.order_line)
            .join(GoodsReceipt, GoodsReceipt.id == GoodsReceiptLine.receipt)
            .where(
                GoodsReceiptLine.tenant_id == tenant_id,
                GoodsReceipt.status == ReceiptStatus.ACCEPTED,
                GoodsReceipt.received_on < first,
            )
        )
        rows = db.execute(
            select(PurchaseOrderLine, PurchaseOrder)
            .join(PurchaseOrder, PurchaseOrder.id == PurchaseOrderLine.order_id)
            .where(
                PurchaseOrderLine.tenant_id == tenant_id,
                PurchaseOrderLine.id.in_(old),
            )
            .order_by(PurchaseOrder.order_number, PurchaseOrderLine.line_number)
        ).all()
        since: dict[UUID, Decimal] = {}
        for line in db.scalars(
            select(GoodsReceiptLine)
            .join(GoodsReceipt, GoodsReceipt.id == GoodsReceiptLine.receipt)
            .where(
                GoodsReceiptLine.tenant_id == tenant_id,
                GoodsReceiptLine.order_line.in_(old),
                GoodsReceipt.status == ReceiptStatus.ACCEPTED,
                GoodsReceipt.received_on >= first,
            )
        ):
            since[line.order_line] = (
                since.get(line.order_line, 0) + line.received - (line.refused or 0)
            )
        billed: dict[UUID, dict[UUID, tuple[Decimal, Decimal]]] = {}
        out = []
        for line, order in rows:
            if order.id not in billed:
                billed[order.id] = ports.billed(db, tenant_id, order.id).lines
            held = billed[order.id].get(line.id, (Decimal(0), Decimal(0)))[0]
            open_ = Decimal(line.quantity_received) - since.get(line.id, 0) - held
            if open_ > 0:
                out.append(
                    (
                        f"Order {order.order_number}, {line.description}: "
                        f"{open_.normalize():f} received, not billed",
                        "procurement.purchase_order",
                        str(order.id),
                    )
                )
        return out


MONTH_ITEMS: Final = Partner("procurement_unbilled", _Unbilled())
