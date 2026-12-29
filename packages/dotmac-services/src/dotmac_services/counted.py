"""The services whose use should be counted, for usage's report: each one that
ran at some time in the period, with its customer."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from uuid import UUID

from dotmac_kernel.display import settings_display
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from dotmac_services.models import ServiceInstance

__all__ = ["counted_services"]


def counted_services(
    db: Session, tenant_id: UUID, first: date, last: date
) -> dict[UUID, UUID | None]:
    zone = settings_display(db, tenant_id).timezone
    opening = datetime.combine(first, time(), tzinfo=zone)
    closing = datetime.combine(last + timedelta(1), time(), tzinfo=zone)
    rows = db.execute(
        select(ServiceInstance.id, ServiceInstance.customer_id).where(
            ServiceInstance.tenant_id == tenant_id,
            ServiceInstance.activated_at < closing,
            or_(
                ServiceInstance.terminated_at.is_(None),
                ServiceInstance.terminated_at >= opening,
            ),
        )
    )
    return dict(rows.tuples().all())
