"""Our devices that leave a service: left at an old address, taken off, and
whether they are back. Runs exactly when services and pon access both run;
drafting the visit to fetch one is the collection link's, where it runs."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from dotmac_kernel.contributions import Contribution, Follower, Partner
from dotmac_kernel.identity import normalize_serial
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.settings_resolver import resolve_value
from dotmac_pon_access.models import Ont
from dotmac_pon_access.service import (
    DEVICE_RECEIVED,
    LEFT_THERE,
    take_back_ont,
)
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_services import ports
from dotmac_services.models import ServiceInstance
from dotmac_services.running import out_device
from dotmac_services.settings import END_DEVICE


def _ont(db: Session, tenant_id: UUID, device_ref: str) -> Ont | None:
    return db.scalar(
        select(Ont).where(
            Ont.tenant_id == tenant_id,
            func.upper(func.trim(Ont.serial_number)) == normalize_serial(device_ref),
        )
    )


def _by_visit(db: Session, tenant_id: UUID) -> bool:
    chosen = resolve_value(db, END_DEVICE.domain, END_DEVICE.key, tenant_id=tenant_id)
    return str(chosen or "").strip() == "visit"


def left_behind(
    db: Session,
    tenant_id: UUID,
    service_id: UUID,
    device_ref: str,
    actor_ref: str,
    fetch: bool = True,
) -> None:
    """Pon access's own take-off: nothing is reset until it is received back."""
    ont = _ont(db, tenant_id, device_ref)
    if ont is None or ont.service_subject_ref != str(service_id):
        return
    take_back_ont(
        db,
        tenant_id=tenant_id,
        ont_id=ont.id,
        reason=LEFT_THERE,
        actor_ref=actor_ref,
        now=datetime.now(UTC),
    )
    service = db.get(ServiceInstance, service_id)
    if (
        fetch
        and service is not None
        and _by_visit(db, tenant_id)
        and not ports.device_theirs(db, service, ont.serial_number)
    ):
        # the service still says the old address: that is where it is fetched
        ports.collect(db, service, ont.serial_number)


def device_off(
    db: Session, service: ServiceInstance, old: str, new: str | None
) -> None:
    """A device off a running service and with nobody: where devices are
    fetched by visit, the visit is drafted. Not where a visit swapped it (the
    installer has it), nor where it went on to another customer."""
    ont = _ont(db, service.tenant_id, old)
    if ont is None or ont.service_subject_ref is not None:
        return
    if ports.device_theirs(db, service, ont.serial_number):
        return
    swapped = None if new is None else _ont(db, service.tenant_id, new)
    if swapped is not None and swapped.visit_id:
        return
    if _by_visit(db, service.tenant_id):
        ports.collect(db, service, ont.serial_number)


def fetched(db: Session, service: ServiceInstance) -> bool:
    """Received back (a finished collection visit is the collection link's to
    say). A device taken off in pon access stays out until it is received."""
    ont = _ont(db, service.tenant_id, out_device(service))
    if ont is None:
        # no record of it elsewhere: taken off the service is dealt with
        return service.device_ref is None
    return ont.service_ended_at is None and ont.service_subject_ref != str(service.id)


def received(db: Session, tenant_id: UUID, device_ref: str) -> None:
    """Back in our hands, at a counter or by a visit: nothing left to fetch."""
    ports.uncollect(db, tenant_id, device_ref)


module = ModuleManifest(
    code="services_devices",
    version="0.1.0",
    joins=("services", "pon_access"),
    effects=("none",),
    contributions=(
        Contribution(ports.LEFT_BEHIND_POINT, Partner("services_devices", left_behind)),
        Contribution(ports.DEVICE_OFF_POINT, Partner("services_devices", device_off)),
        Contribution(ports.FETCHED_POINT, Partner("services_devices", fetched)),
    ),
    followers=(Follower(DEVICE_RECEIVED, received),),
)

__all__ = ["device_off", "fetched", "left_behind", "module"]
