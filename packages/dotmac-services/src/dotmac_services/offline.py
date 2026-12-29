"""Running services whose connection is down, for ``customers.offline_services``.

A module that sees the network contributes to ``services.sessions``, without
this one importing it: ``Partner(code, target)`` where target has
``offline_since(db, tenant_id, service_ids, *, now, quiet_minutes)`` giving
``{service_id: last seen}`` and raising where it cannot know. With nobody
contributing nobody is listed; where that is because the module was switched
off, ``unknown`` says so and the list says it too.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import (
    ContributionError,
    active_contributions,
    missing_parts,
)
from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    SettingValueType,
    register_specs,
    resolve,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_services.contracts import ServiceStatus
from dotmac_services.models import ServiceInstance, ServiceOutage

SESSIONS_POINT: Final = "services.sessions"

QUIET_MINUTES: SettingSpec[int] = SettingSpec(
    domain=SettingDomain("services"),
    key="offline.quiet_minutes",
    value_type=SettingValueType("integer"),
    default=60,
    min_value=5,
    label="Connection counted as down after (minutes without a word)",
    description="The same time without any report at all means the feed is down "
    "and nobody is listed.",
)
register_specs([QUIET_MINUTES])


def _sessions() -> list[Any]:
    try:
        found: Any = active_contributions(SESSIONS_POINT)
    except ContributionError:
        return []
    return [x.target for x in found]


class Offline:
    def unknown(self) -> bool:
        """Whether what sees the network is switched off: who is offline is
        then not known. One that never ran is nobody."""
        return bool(missing_parts(SESSIONS_POINT))

    def found(
        self, db: Session, tenant_id: UUID, now: datetime
    ) -> list[dict[str, Any]]:
        ports = _sessions()
        if not ports:
            return []
        # only what should be connected: paused, stopped and ended are not offline
        running = {
            row.id: row
            for row in db.scalars(
                select(ServiceInstance).where(
                    ServiceInstance.tenant_id == tenant_id,
                    ServiceInstance.status == ServiceStatus.ACTIVE,
                    ServiceInstance.customer_id.is_not(None),
                )
            )
        }
        quiet = int(resolve(db, QUIET_MINUTES, tenant_id=tenant_id))
        since: dict[UUID, datetime] = {}
        for port in ports:
            since.update(
                port.offline_since(
                    db, tenant_id, tuple(running), now=now, quiet_minutes=quiet
                )
            )
        hit = db.execute(
            select(ServiceOutage.service_id, ServiceOutage.customer_id).where(
                ServiceOutage.tenant_id == tenant_id,
                ServiceOutage.ended_at.is_(None),
            )
        ).all()
        down_services = {service for service, _ in hit}
        down_customers = {customer for _, customer in hit if customer is not None}
        down = [running[service_id] for service_id in since if service_id in running]
        found = []
        for row in down:
            outage = row.id in down_services or row.customer_id in down_customers
            found.append(
                {
                    "customer_id": row.customer_id,
                    "service_id": row.id,
                    "service_name": row.label,
                    "since": since[row.id],
                    "address_id": row.address_id,
                    "subscription_id": row.subscription_id,
                    "outage": outage,
                }
            )
        return found


OFFLINE = Offline()

__all__ = ["OFFLINE", "QUIET_MINUTES", "SESSIONS_POINT", "Offline"]
