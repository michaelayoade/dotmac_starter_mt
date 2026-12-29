"""A customer is found by an address of theirs: who has it now, or who had it on
a day ("192.0.2.7 2026-03-01", the company's own day). Runs exactly when
addresses, services and customers all run; reading only."""

from __future__ import annotations

from uuid import UUID

from dotmac_customers.found_by import SEARCH_KEYS_POINT, SearchKey
from dotmac_ipam import RIGHT, services_at_address
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.modules import ModuleManifest
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_services.models import ServiceInstance


def _by_address(
    db: Session, tenant_id: UUID, words: str, limit: int
) -> list[tuple[UUID, str]]:
    said = dict(services_at_address(db, tenant_id, words, limit))
    if not said:
        return []
    rows = db.execute(
        select(ServiceInstance.id, ServiceInstance.customer_id).where(
            ServiceInstance.tenant_id == tenant_id,
            ServiceInstance.id.in_(said),
            ServiceInstance.customer_id.is_not(None),
        )
    )
    return [(customer, said[service]) for service, customer in rows]


module = ModuleManifest(
    code="ipam_customer_search",
    version="0.1.0a1",
    core=False,
    joins=("ipam", "services", "customers"),
    job_package="dotmac_services",
    effects=("none",),
    contributions=(
        Contribution(
            SEARCH_KEYS_POINT,
            Partner(
                "ipam_customer_search",
                SearchKey("ip_address", RIGHT, _by_address),
            ),
        ),
    ),
)

__all__ = ["module"]
