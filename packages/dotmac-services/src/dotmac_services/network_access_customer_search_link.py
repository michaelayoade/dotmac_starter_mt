"""A customer is found by the login of their service. Runs exactly when network
access, services and customers all run; reading only."""

from __future__ import annotations

from uuid import UUID

from dotmac_customers.found_by import SEARCH_KEYS_POINT, SearchKey
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.modules import ModuleManifest
from dotmac_network_access import READ, services_by_login
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_services.models import ServiceInstance


def _by_login(
    db: Session, tenant_id: UUID, words: str, limit: int
) -> list[tuple[UUID, str]]:
    logins = services_by_login(db, tenant_id, words, limit)
    if not logins:
        return []
    rows = db.execute(
        select(ServiceInstance.id, ServiceInstance.customer_id).where(
            ServiceInstance.tenant_id == tenant_id,
            ServiceInstance.id.in_(logins),
            ServiceInstance.customer_id.is_not(None),
        )
    )
    return [(customer, f"Login {logins[service]}") for service, customer in rows]


module = ModuleManifest(
    code="network_access_customer_search",
    version="0.1.0a1",
    core=False,
    joins=("network_access", "services", "customers"),
    job_package="dotmac_services",
    effects=("none",),
    contributions=(
        Contribution(
            SEARCH_KEYS_POINT,
            Partner(
                "network_access_customer_search",
                SearchKey("login", READ, _by_login),
            ),
        ),
    ),
)

__all__ = ["module"]
