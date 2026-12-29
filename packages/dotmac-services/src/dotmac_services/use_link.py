"""What usage counted for a service, for what is charged above the allowance.
Runs exactly when services, usage and usage rating all run."""

from __future__ import annotations

from datetime import UTC, date, datetime
from uuid import UUID

from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.modules import ModuleManifest
from dotmac_usage.counting import (
    countable_from,
    first_read,
    others_days,
    read_place,
    unclear_between,
    unread_days,
    used_between,
)
from dotmac_usage_rating.periods import USE_POINT
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_services.models import ServiceInstance


class Use:
    def used_bytes(
        self, db: Session, tenant_id: UUID, service_id: UUID, first: date, last: date
    ) -> int | None:
        return used_between(db, tenant_id, service_id, first, last)

    def others_days(
        self,
        db: Session,
        tenant_id: UUID,
        service_id: UUID,
        customer_id: UUID | None,
        first: date,
        last: date,
    ) -> list[date]:
        return others_days(db, tenant_id, service_id, customer_id, first, last)

    def countable_from(self, db: Session, tenant_id: UUID) -> date | None:
        return countable_from(db, tenant_id)

    def read_up_to(self, db: Session, tenant_id: UUID) -> datetime | None:
        return read_place(db, tenant_id)

    def first_read(self, db: Session, tenant_id: UUID, service_id: UUID) -> date | None:
        return first_read(db, tenant_id, service_id)

    def unclear_bytes(
        self, db: Session, tenant_id: UUID, service_id: UUID, first: date, last: date
    ) -> int:
        return unclear_between(db, tenant_id, service_id, first, last)

    def unread_days(
        self, db: Session, tenant_id: UUID, service_id: UUID, first: date, last: date
    ) -> list[date]:
        return unread_days(
            db, tenant_id, service_id, first, last, now=datetime.now(UTC)
        )

    def services(self, db: Session, tenant_id: UUID) -> list[UUID]:
        return list(
            db.scalars(
                select(ServiceInstance.id).where(
                    ServiceInstance.tenant_id == tenant_id,
                    ServiceInstance.activated_at.is_not(None),
                )
            )
        )


module = ModuleManifest(
    code="services_use",
    version="0.1.0",
    joins=("services", "usage", "usage_rating"),
    effects=("none",),
    contributions=(Contribution(USE_POINT, Partner("services_use", Use())),),
)

__all__ = ["Use", "module"]
