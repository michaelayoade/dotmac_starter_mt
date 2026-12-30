"""A visit to collect our equipment when a service ends. Runs exactly when
services and work orders both run; each works without the other. A person plans
the visit or lets it go, and nothing is charged."""

from __future__ import annotations

from uuid import UUID

from dotmac_kernel.contributions import Contribution, Follower, Partner
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.settings_resolver import resolve_value
from dotmac_work_orders.records import (
    collection_done,
    draft_collection,
    drop_collections,
)
from sqlalchemy.orm import Session

from dotmac_services import ports
from dotmac_services.contracts import ServiceStatus
from dotmac_services.models import ServiceInstance
from dotmac_services.running import device_return, out_device
from dotmac_services.settings import END_DEVICE_AGAIN_DAYS


def collect(
    db: Session, service: ServiceInstance, device: str, again_days: int = 0
) -> None:
    """A draft visit to fetch this device from the service's address."""
    customer, address = service.customer_id, ""
    people = (
        [] if customer is None else ports.people_of(db, service.tenant_id, customer)
    )
    places = ports.places()
    if places is not None and customer and service.address_id:
        address = (
            places.of_customer(db, service.tenant_id, customer, str(service.address_id))
            or ""
        )
    draft_collection(
        db,
        tenant_id=service.tenant_id,
        service_id=service.id,
        device_ref=device,
        address=address,
        customer=people[0] if people else None,
        again_days=again_days,
    )


def uncollect(db: Session, tenant_id: UUID, device: str) -> None:
    drop_collections(db, tenant_id=tenant_id, device_ref=device)


def _draft(db: Session, service: ServiceInstance) -> None:
    """Drafted once; also where the customer was to bring it and didn't."""
    device = out_device(service)
    if not device:
        return
    spec = END_DEVICE_AGAIN_DAYS
    days = resolve_value(db, spec.domain, spec.key, tenant_id=service.tenant_id)
    collect(db, service, device, int(days or 0))


def _ended(
    db: Session, service: ServiceInstance, was: ServiceStatus, status: ServiceStatus
) -> None:
    if status is ServiceStatus.TERMINATED and device_return(db, service) == "visit":
        _draft(db, service)


def _brought_back(db: Session, service: ServiceInstance) -> bool:
    return collection_done(
        db,
        tenant_id=service.tenant_id,
        service_id=service.id,
        device_ref=out_device(service),
    )


module = ModuleManifest(
    code="services_collection",
    version="0.1.0",
    joins=("services", "work_orders"),
    effects=("none",),
    contributions=(
        Contribution(
            ports.COLLECTED_POINT, Partner("services_collection", _brought_back)
        ),
        Contribution(ports.COLLECT_POINT, Partner("services_collection", collect)),
        Contribution(ports.UNCOLLECT_POINT, Partner("services_collection", uncollect)),
    ),
    followers=(
        Follower("services.status_changed", _ended),
        Follower("services.device_overdue", _draft),
    ),
)

__all__ = ["module"]
