"""What this module says of a customer on their timeline (``customers.timeline``):
its own tables, one account, newest first. A link: runs exactly while services
and customers run; reading only."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

from dotmac_customers import TIMELINE_POINT, Account, Moment, Source
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.modules import ModuleManifest
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_services.models import ServiceInstance, ServiceLifecycleEvent


def _word(status: str) -> str:
    """As the service's own pages say it."""
    return status.replace("_", " ").capitalize()


def _states(db: Session, a: Account, limit: int, offset: int) -> Sequence[Moment]:
    """A service switched on, stopped or ended. The reason stays on the service."""
    event, service = ServiceLifecycleEvent, ServiceInstance
    rows = db.execute(
        select(
            event.id,
            event.service_id,
            event.occurred_at,
            service.label,
            event.from_status,
            event.to_status,
        )
        .join(
            service,
            (service.tenant_id == event.tenant_id) & (service.id == event.service_id),
        )
        .where(service.tenant_id == a.tenant_id, service.customer_id == a.id)
        .order_by(event.occurred_at.desc(), event.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return tuple(
        Moment(
            str(service_id),
            when,
            f"{label}: {_word(before.value)} to {_word(after.value)}",
            _word(after.value),
            line=str(key),
        )
        for key, service_id, when, label, before, after in rows
    )


STATES: Final = Source("services.states", "service", "Service", _states)

module = ModuleManifest(
    code="services_customer_timeline",
    version="0.1.0a1",
    core=False,
    joins=("services", "customers"),
    job_package="dotmac_services",
    effects=("none",),
    contributions=(Contribution(TIMELINE_POINT, Partner("services.states", STATES)),),
)

__all__ = ["STATES", "module"]
