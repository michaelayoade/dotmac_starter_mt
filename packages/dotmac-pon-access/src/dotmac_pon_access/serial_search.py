"""Which services a handed-out device serves: what a search that starts with a
serial number asks here. Reading only."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_pon_access.models import Ont

RIGHT = "pon_access.customer_device.read"


def services_by_serial(db: Session, tenant_id: UUID, words: str) -> tuple[UUID, ...]:
    """The services of the devices with this whole serial number; a device with
    no service gives nothing.

    Asks no right: the caller asks ``RIGHT`` before it calls this
    (``dotmac_customers.found_by.found`` does, for the customer search)."""
    serial = words.upper()
    services: list[UUID] = []
    for ref in db.scalars(
        select(Ont.service_subject_ref).where(
            Ont.tenant_id == tenant_id,
            func.upper(Ont.serial_number) == serial,
        )
    ):
        try:
            services.append(UUID(str(ref)))
        except ValueError:
            continue
    return tuple(services)
