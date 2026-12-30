"""What of services still stands before a customer is closed
(``customers.still_stands``): running or planned services, and devices of ours
still out from ended ones."""

from __future__ import annotations

from typing import Final
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from dotmac_services import ports
from dotmac_services.definitions import READ
from dotmac_services.models import (
    ServiceFormerHolder,
    ServiceInstance,
    ServiceOutage,
    ServiceStatus,
)
from dotmac_services.running import device_return, out_device
from dotmac_services.settings import CLOSE_DEVICES_OUT, CLOSE_RUNNING_SERVICES

_Item = tuple[str, str, str]


def _ever_served(db: Session, tenant_id: UUID, account_id: UUID) -> bool:
    for model in (ServiceInstance, ServiceFormerHolder, ServiceOutage):
        found = select(model.id).where(
            model.tenant_id == tenant_id, model.customer_id == account_id
        )
        if db.scalar(found.limit(1)) is not None:
            return True
    return False


class _Running:
    label = "Services still running or planned"
    right = READ
    level = CLOSE_RUNNING_SERVICES
    step = 20

    def ever_in(self, db: Session, tenant_id: UUID, account_id: UUID) -> bool:
        return _ever_served(db, tenant_id, account_id)

    def open_in(self, db: Session, tenant_id: UUID, account_id: UUID) -> list[_Item]:
        rows = db.scalars(
            select(ServiceInstance)
            .where(
                ServiceInstance.tenant_id == tenant_id,
                ServiceInstance.customer_id == account_id,
                ServiceInstance.status != ServiceStatus.TERMINATED,
            )
            .order_by(ServiceInstance.label, ServiceInstance.id)
        )
        return [
            (f"{row.label or 'Service'}: {row.status.value}", "service", str(row.id))
            for row in rows
        ]


class _DevicesOut:
    label = "Devices of ours still out"
    right = READ
    level = CLOSE_DEVICES_OUT
    step = 30

    def ever_in(self, db: Session, tenant_id: UUID, account_id: UUID) -> bool:
        return _ever_served(db, tenant_id, account_id)

    def open_in(self, db: Session, tenant_id: UUID, account_id: UUID) -> list[_Item]:
        rows = db.scalars(
            select(ServiceInstance)
            .where(
                ServiceInstance.tenant_id == tenant_id,
                ServiceInstance.customer_id == account_id,
                ServiceInstance.status == ServiceStatus.TERMINATED,
                or_(
                    ServiceInstance.device_ref.is_not(None),
                    ServiceInstance.end_device_ref.is_not(None),
                ),
            )
            .order_by(ServiceInstance.label, ServiceInstance.id)
        )
        return [
            (f"{row.label or 'Service'}: {out_device(row)}", "service", str(row.id))
            for row in rows
            if device_return(db, row) != "keep" and not ports.device_fetched(db, row)
        ]


RUNNING: Final = _Running()
DEVICES_OUT: Final = _DevicesOut()

__all__ = ["DEVICES_OUT", "RUNNING"]
