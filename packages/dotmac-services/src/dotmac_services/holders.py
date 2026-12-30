"""Which services can hold an address, for whoever allocates them."""

from __future__ import annotations

from uuid import UUID

from dotmac_kernel.lists import ListContext
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_services.contracts import ServiceStatus
from dotmac_services.definitions import READ
from dotmac_services.models import ServiceInstance


class Holders:
    def choices(self, ctx: ListContext) -> list[tuple[str, str]]:
        """Running and waiting services, for whoever may see them."""
        if not ctx.can(READ):
            return []
        rows = ctx.db.execute(
            select(ServiceInstance.id, ServiceInstance.label)
            .where(
                ServiceInstance.tenant_id == ctx.tenant_id,
                ServiceInstance.status != ServiceStatus.TERMINATED,
            )
            .order_by(ServiceInstance.label, ServiceInstance.id)
        )
        return [(str(row[0]), row[1] or str(row[0])) for row in rows]

    def customer(self, db: Session, tenant_id: UUID, holder: UUID) -> UUID | None:
        """Whose service this is."""
        return db.scalar(
            select(ServiceInstance.customer_id).where(
                ServiceInstance.tenant_id == tenant_id, ServiceInstance.id == holder
            )
        )

    def names(
        self, db: Session, tenant_id: UUID, holders: list[UUID]
    ) -> dict[UUID, str]:
        rows = db.execute(
            select(ServiceInstance.id, ServiceInstance.label).where(
                ServiceInstance.tenant_id == tenant_id,
                ServiceInstance.id.in_(holders),
            )
        )
        return {row[0]: row[1] or str(row[0]) for row in rows}


__all__ = ["Holders"]
