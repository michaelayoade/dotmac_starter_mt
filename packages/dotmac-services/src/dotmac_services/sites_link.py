"""What a network site is called, for the address a move keeps or releases.
Runs exactly when services and the network's inventory both run."""

from __future__ import annotations

from uuid import UUID

from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.modules import ModuleManifest
from dotmac_network_inventory.models import Site
from sqlalchemy.orm import Session

from dotmac_services.ports import SITE_NAMES_POINT


def site_name(db: Session, tenant_id: UUID, site: UUID) -> str | None:
    row = db.get(Site, site)
    if row is None or row.tenant_id != tenant_id:
        return None
    return str(row.name)


module = ModuleManifest(
    code="services_sites",
    version="0.1.0",
    joins=("services", "network_inventory"),
    effects=("none",),
    contributions=(
        Contribution(SITE_NAMES_POINT, Partner("services_sites", site_name)),
    ),
)

__all__ = ["module", "site_name"]
