"""Beside the charging switch: how many running services have no login and no
device, so that a stop changes the record only. A count, asking no money; it
holds nothing up, as a fixed line has no login. A link of services,
subscriptions, network access and money flows; money flows' point is named as
text, as services never imports money flows."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.lists import ListContext
from dotmac_kernel.modules import ModuleManifest
from dotmac_network_access.models import AccessLogin
from sqlalchemy import select

from dotmac_services.contracts import ServiceStatus
from dotmac_services.models import ServiceInstance


@dataclass(frozen=True, slots=True)
class _Count:
    """Money flows' ``WouldAsk``, field for field."""

    what: str
    services: int
    currency: str = ""
    total: Decimal = Decimal(0)
    oldest: date | None = None
    counted: bool = True


class _Unlinked:
    def would_ask(self, ctx: ListContext, from_day: date) -> Iterable[_Count]:
        running = ctx.db.scalars(
            select(ServiceInstance.id).where(
                ServiceInstance.tenant_id == ctx.tenant_id,
                ServiceInstance.activated_at.is_not(None),
                ServiceInstance.status != ServiceStatus.TERMINATED,
                ServiceInstance.device_ref.is_(None),
            )
        ).all()
        if not running:
            return
        logins = set(
            ctx.db.scalars(
                select(AccessLogin.service_ref).where(
                    AccessLogin.tenant_id == ctx.tenant_id,
                    AccessLogin.service_ref.is_not(None),
                )
            )
        )
        unlinked = sum(str(found) not in logins for found in running)
        if unlinked:
            yield _Count(
                "Running with nothing linked on the network: "
                "a stop changes the record only",
                unlinked,
            )


module = ModuleManifest(
    code="services_unlinked",
    version="0.1.0",
    joins=("services", "subscriptions", "network_access", "money_flows"),
    effects=("none",),
    contributions=(
        Contribution(
            "money_flows.charge_previews",
            Partner("services_unlinked", _Unlinked(), part="network links"),
        ),
    ),
)

__all__ = ["module"]
