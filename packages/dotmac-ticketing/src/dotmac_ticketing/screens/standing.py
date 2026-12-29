"""Open tickets, named to ``customers.still_stands`` before a customer is closed."""

from __future__ import annotations

from typing import Any, Final
from uuid import UUID

from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    SettingValueType,
    register_specs,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_ticketing.models import TenantTicket
from dotmac_ticketing.screens.definitions import RUNNING

LEVEL: Final[SettingSpec[str]] = SettingSpec(
    domain=SettingDomain("ticketing"),
    key="close_open_tickets",
    value_type=SettingValueType.string,
    default="warn",
    label="Open tickets when a customer is closed",
    description="nothing, warn, or block: not closed while any ticket is open.",
    allowed={"nothing", "warn", "block"},
)
register_specs([LEVEL])


class _Open:
    label = "Open tickets"
    right = "ticketing.read"
    level = LEVEL

    def ever_in(self, db: Session, tenant_id: UUID, account_id: UUID) -> bool:
        found = select(TenantTicket.id).where(
            TenantTicket.tenant_id == tenant_id,
            TenantTicket.customer_id == account_id,
        )
        return db.scalar(found.limit(1)) is not None

    def open_in(
        self, db: Session, tenant_id: UUID, account_id: UUID
    ) -> list[tuple[str, str, str]]:
        rows: Any = db.scalars(
            select(TenantTicket)
            .where(
                TenantTicket.tenant_id == tenant_id,
                TenantTicket.customer_id == account_id,
                TenantTicket.status.in_(RUNNING),
            )
            .order_by(TenantTicket.number, TenantTicket.id)
        )
        return [(f"{row.number}: {row.title}", "ticket", str(row.id)) for row in rows]


OPEN: Final = _Open()
