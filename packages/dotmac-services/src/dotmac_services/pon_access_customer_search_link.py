"""A customer is found by the serial number of a device handed to them. Runs
exactly when customer devices, services and customers all run; reading only."""

from __future__ import annotations

from uuid import UUID

from dotmac_customers.found_by import SEARCH_KEYS_POINT, SearchKey
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.modules import ModuleManifest
from dotmac_pon_access import RIGHT, services_by_serial
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_services.models import ServiceInstance


def _by_serial(
    db: Session, tenant_id: UUID, words: str, limit: int
) -> list[tuple[UUID, str]]:
    """The whole serial number only; a device with no service finds nobody."""
    services = services_by_serial(db, tenant_id, words)
    if not services:
        return []
    rows = db.scalars(
        select(ServiceInstance.customer_id)
        .where(
            ServiceInstance.tenant_id == tenant_id,
            ServiceInstance.id.in_(services),
            ServiceInstance.customer_id.is_not(None),
        )
        .limit(limit)
    )
    return [(customer, f"Device {words.upper()}") for customer in rows]


module = ModuleManifest(
    code="pon_access_customer_search",
    version="0.1.0a1",
    core=False,
    joins=("pon_access", "services", "customers"),
    job_package="dotmac_services",
    effects=("none",),
    contributions=(
        Contribution(
            SEARCH_KEYS_POINT,
            Partner(
                "pon_access_customer_search",
                SearchKey("serial", RIGHT, _by_serial),
            ),
        ),
    ),
)

__all__ = ["module"]
