"""Somebody hears of a service that should be on and is not confirmed (D-952).
Runs while services, network access, network control and monitoring all do."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Final
from uuid import UUID

from dotmac_kernel.contributions import Contribution, Partner, link_on
from dotmac_kernel.identity import normalize_serial
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.settings_resolver import resolve_value
from dotmac_network_access.models import AccessLogin
from dotmac_network_control import settings as control_settings
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_services import network_link
from dotmac_services.contracts import ServiceStatus
from dotmac_services.models import ServiceInstance, ServiceLifecycleEvent
from dotmac_services.running import is_on

#: Said where nothing here switches the device: it is only worth an alarm where
#: we had switched it off.
_NOT_SWITCHABLE: Final = (
    "this device can't be switched from here yet",
    "the switch values are not set up",
)


def _named(service: ServiceInstance) -> str:
    return f"{(service.label or 'service')[:60]} ({service.customer_reference[:30]})"


def _minutes(db: Session, tenant_id: UUID) -> int:
    return int(
        resolve_value(
            db,
            control_settings.NETWORK_DOMAIN,
            control_settings.FAILURES_TOLD_MINUTES.key,
            tenant_id=tenant_id,
        )
        or 0
    )


class _Waiting:
    """One line a service that should be on, that the network has not confirmed
    for longer than a failed change stands before it is an alarm. At 0, "never
    an alarm", the line still opens after the usual minutes and only the message
    stays away: a customer without service is never unseen."""

    def quiet(self, db: Session, tenant_id: UUID) -> bool:
        return not _minutes(db, tenant_id)

    def rising(self, db: Session, tenant_id: UUID) -> list[str]:
        if not link_on(db, tenant_id, network_link.module.code):
            return []
        minutes = _minutes(db, tenant_id) or int(
            control_settings.FAILURES_TOLD_MINUTES.default
        )
        before = datetime.now(UTC) - timedelta(minutes=minutes)
        # the last change of the service: never later than since when it waits
        changed = dict(
            db.execute(
                select(
                    ServiceLifecycleEvent.service_id,
                    func.max(ServiceLifecycleEvent.occurred_at),
                )
                .where(ServiceLifecycleEvent.tenant_id == tenant_id)
                .group_by(ServiceLifecycleEvent.service_id)
            ).all()
        )
        lines = set()
        for service in db.scalars(
            select(ServiceInstance).where(
                ServiceInstance.tenant_id == tenant_id,
                ServiceInstance.status != ServiceStatus.TERMINATED,
                ServiceInstance.activated_at.is_not(None),
                ServiceInstance.network_on.is_(None),
            )
        ):
            since = changed.get(service.id) or service.activated_at
            if not is_on(service.status) or since is None:
                continue
            if since.replace(tzinfo=since.tzinfo or UTC) > before:
                continue
            if service.network_problem == network_link._NOT_TOLD:
                continue  # switched on a moment ago: the run has not told it yet
            line = _waiting_line(db, tenant_id, service)
            if line:
                lines.add(line)
        return sorted(lines)


def _waiting_line(db: Session, tenant_id: UUID, service: ServiceInstance) -> str:
    """What the alarm says. It stays the same from run to run while the cause
    does, so nobody is told twice."""
    login = db.scalar(
        select(AccessLogin.id).where(
            AccessLogin.tenant_id == tenant_id,
            AccessLogin.service_ref == str(service.id),
        )
    )
    if login is None and not service.device_ref:
        return ""  # nothing of it is on the network
    if service.device_ref and network_link._device_is_anothers(db, tenant_id, service):
        other = db.scalar(
            select(ServiceInstance)
            .where(
                ServiceInstance.tenant_id == tenant_id,
                ServiceInstance.id != service.id,
                ServiceInstance.status != ServiceStatus.TERMINATED,
                func.upper(func.trim(ServiceInstance.device_ref))
                == normalize_serial(service.device_ref),
            )
            .order_by(ServiceInstance.id)
            .limit(1)
        )
        if other is None:
            return (
                "Not confirmed on, its device is recorded with another customer: "
                f"{_named(service)}"
            )
        both = " and ".join(sorted((_named(service), _named(other))))
        return f"Not confirmed on, two services name one device: {both}"
    if (
        service.network_problem in _NOT_SWITCHABLE
        and not network_link._Network().stopped(db, tenant_id, service.id)
    ):
        return ""  # it was never switched off from here
    return f"Should be on, the network has not confirmed it: {_named(service)}"


module = ModuleManifest(
    code="services_network_alarms",
    version="0.1.0",
    joins=("services", "network_access", "network_control", "network_observability"),
    effects=("none",),
    contributions=(
        Contribution(
            "network_observability.troubles",
            Partner("services_network_alarms", _Waiting()),
        ),
    ),
)

__all__ = ["module"]
