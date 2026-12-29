"""The speeds of a service's plan, for what the network is told. Runs exactly
when services and subscriptions both run."""

from __future__ import annotations

from uuid import UUID

from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.modules import ModuleManifest
from dotmac_subscriptions import speeds_of
from sqlalchemy.orm import Session

from dotmac_services.ports import SPEEDS_POINT


class PlanSpeeds:
    def plan(
        self, db: Session, tenant_id: UUID, subscription_id: UUID
    ) -> tuple[int, int] | None:
        said = speeds_of(db, tenant_id, subscription_id)
        if said is None or said.down_kbps is None or said.up_kbps is None:
            return None
        return said.down_kbps, said.up_kbps

    def committed(
        self, db: Session, tenant_id: UUID, subscription_id: UUID
    ) -> tuple[int, int] | None:
        held = speeds_of(db, tenant_id, subscription_id)
        if held is None:
            return None
        down, up = held.committed_down_kbps, held.committed_up_kbps
        return (down, up) if down and up else None


module = ModuleManifest(
    code="services_speeds",
    version="0.1.0",
    joins=("services", "subscriptions"),
    effects=("none",),
    contributions=(
        Contribution(SPEEDS_POINT, Partner("services_speeds", PlanSpeeds())),
    ),
)

__all__ = ["PlanSpeeds", "module"]
