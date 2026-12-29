"""A customer is found by the serial number of the device on a service. Runs
exactly when services and customers run; reading only."""

from __future__ import annotations

from uuid import UUID

from dotmac_customers.found_by import SEARCH_KEYS_POINT, SearchKey
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.modules import ModuleManifest
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from dotmac_services.definitions import READ
from dotmac_services.models import ServiceInstance


def _by_serial(
    db: Session, tenant_id: UUID, words: str, limit: int
) -> list[tuple[UUID, str]]:
    """The whole serial number only."""
    serial = words.upper()
    rows = db.scalars(
        select(ServiceInstance.customer_id)
        .where(
            ServiceInstance.tenant_id == tenant_id,
            ServiceInstance.customer_id.is_not(None),
            or_(
                func.upper(ServiceInstance.device_ref) == serial,
                func.upper(ServiceInstance.end_device_ref) == serial,
            ),
        )
        .limit(limit)
    )
    return [(customer, f"Serial {serial}") for customer in rows]


module = ModuleManifest(
    code="services_customer_search",
    version="0.1.0a1",
    core=False,
    joins=("services", "customers"),
    job_package="dotmac_services",
    effects=("none",),
    contributions=(
        Contribution(
            SEARCH_KEYS_POINT,
            Partner("services_customer_search", SearchKey("serial", READ, _by_serial)),
        ),
    ),
)

__all__ = ["module"]
