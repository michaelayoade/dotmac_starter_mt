"""Charging is not switched on while a service loaded as running has no record:
a stop for non-payment, the customer's own pause and a visit could not reach it.
The services run makes the records by itself. A link of services, subscriptions
and money flows, with no switch of its own. It names money flows' point as text:
services never imports money flows."""

from __future__ import annotations

from uuid import UUID

from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.modules import ModuleManifest
from sqlalchemy.orm import Session

from dotmac_services.jobs import not_recorded


class _Loaded:
    def why_not(self, db: Session, tenant_id: UUID) -> str | None:
        missing = len(not_recorded(db, tenant_id))
        if not missing:
            return None
        return (
            f"{missing} services loaded as running have no service record yet. "
            "It is made by itself: try again in a few minutes. If this number stays, "
            "the run of services says why."
        )


module = ModuleManifest(
    code="services_loaded",
    version="0.1.0",
    joins=("services", "subscriptions", "money_flows"),
    effects=("none",),
    contributions=(
        Contribution(
            "money_flows.charge_blockers",
            Partner("services_loaded", _Loaded(), part="services loaded as running"),
        ),
    ),
)

__all__ = ["module"]
