"""The services standing on an address, named before a change of that place is
accepted. Runs exactly when services and customers run; reading only, and no
service moves."""

from __future__ import annotations

from uuid import UUID

from dotmac_customers.place_changes import HANGS_POINT, PlaceHangs
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.modules import ModuleManifest
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_services.contracts import ServiceStatus
from dotmac_services.definitions import READ
from dotmac_services.models import ServiceInstance


def _on_address(
    db: Session, tenant_id: UUID, account_id: UUID, address_id: UUID
) -> list[str]:
    rows = db.execute(
        select(ServiceInstance.id, ServiceInstance.label)
        .where(
            ServiceInstance.tenant_id == tenant_id,
            ServiceInstance.address_id == address_id,
            ServiceInstance.status != ServiceStatus.TERMINATED,
        )
        .order_by(ServiceInstance.label, ServiceInstance.id)
    )
    return [f"Service {label or service}" for service, label in rows]


module = ModuleManifest(
    code="services_customer_places",
    version="0.1.0a1",
    core=False,
    joins=("services", "customers"),
    job_package="dotmac_services",
    effects=("none",),
    contributions=(
        Contribution(
            HANGS_POINT,
            Partner(
                "services_customer_places",
                PlaceHangs("services", READ, _on_address),
            ),
        ),
    ),
)

__all__ = ["module"]
