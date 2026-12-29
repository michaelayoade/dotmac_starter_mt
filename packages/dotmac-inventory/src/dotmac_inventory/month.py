"""What the store says is still open before a month closes."""

from __future__ import annotations

from datetime import date
from typing import Final
from uuid import UUID

from dotmac_kernel.contributions import Partner
from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, register_specs
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_inventory.contracts import DocumentKind, DocumentStatus
from dotmac_inventory.models import StockDocument
from dotmac_inventory.settings import AREA

MONTH_MOVEMENTS: Final[SettingSpec[str]] = SettingSpec(
    domain=SettingDomain(AREA),
    key="month_stock_not_booked",
    value_type=SettingValueType.string,
    default="warn",
    label="Stock movements and counts not finished at month close",
    description="nothing, warn, or block: the month does not close without it.",
    allowed={"nothing", "warn", "block"},
)
register_specs([MONTH_MOVEMENTS])


class _Movements:
    code = "inventory_movements"
    label = "Stock movements not booked, counts not finished"
    right = "inventory.stock_movement.read"
    level = MONTH_MOVEMENTS

    def open_in(
        self, db: Session, tenant_id: UUID, first: date, last: date
    ) -> list[tuple[str, str, str]]:
        """Drafts dated up to the month's last day."""
        rows = db.scalars(
            select(StockDocument)
            .where(
                StockDocument.tenant_id == tenant_id,
                StockDocument.status == DocumentStatus.DRAFT,
                StockDocument.happened_on <= last,
            )
            .order_by(StockDocument.happened_on, StockDocument.number)
        )
        return [
            (
                f"Count {x.number} is not finished"
                if x.movement == DocumentKind.COUNT
                else f"Stock movement {x.number} is not booked",
                "inventory.stock_movement",
                str(x.id),
            )
            for x in rows
        ]


MONTH_ITEMS: Final = Partner("inventory_movements", _Movements())
