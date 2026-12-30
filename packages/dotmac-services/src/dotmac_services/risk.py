"""A customer whose service is paused or stopped, for ``customers.risk_facts``."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, timedelta
from uuid import UUID

from dotmac_kernel.display import company_day
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_services.contracts import ServiceStatus
from dotmac_services.models import ServiceInstance


class Paused:
    label = "Service paused or stopped"
    right = "services.service.read"
    numbers = ("paused_days",)

    def found(
        self, db: Session, tenant_id: UUID, numbers: Sequence[int], now: datetime
    ) -> dict[UUID, tuple[str, date | None]]:
        rows = db.execute(
            select(
                ServiceInstance.customer_id,
                ServiceInstance.label,
                ServiceInstance.off_since,
            )
            .where(
                ServiceInstance.tenant_id == tenant_id,
                ServiceInstance.customer_id.is_not(None),
                ServiceInstance.status.in_(
                    (ServiceStatus.PAUSED, ServiceStatus.SUSPENDED)
                ),
                ServiceInstance.off_since <= now - timedelta(days=numbers[0]),
            )
            .order_by(ServiceInstance.off_since.desc())
        )
        found = {}
        for customer, label, since in rows:  # the longest is read last
            day = company_day(db, tenant_id, since)
            found[customer] = (f"{label} is off since {day:%d %b %Y}", day)
        return found


PAUSED = Paused()

__all__ = ["PAUSED", "Paused"]
