"""Which of these services have ended: read again by whoever missed the
message. Only reads."""

from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_services import ports
from dotmac_services.contracts import ServiceStatus
from dotmac_services.models import ServiceInstance


class EndedServices:
    def ended(self, db: Session, tenant_id: UUID, refs: Sequence[str]) -> set[str]:
        ids = []
        for ref in refs:
            try:
                ids.append(UUID(ref))
            except ValueError:
                continue
        return {
            str(found)
            for found in db.scalars(
                select(ServiceInstance.id).where(
                    ServiceInstance.tenant_id == tenant_id,
                    ServiceInstance.id.in_(ids),
                    ServiceInstance.status == ServiceStatus.TERMINATED,
                )
            )
        }

    def facts(
        self, db: Session, tenant_id: UUID, ref: str
    ) -> tuple[tuple[str, ...], str | None, str, str] | None:
        """``(its references, customer, address in words, device named on it)``
        of one service, for whoever is about to give it a device."""
        try:
            row = db.get(ServiceInstance, UUID(ref))
        except ValueError:
            return None
        if row is None or row.tenant_id != tenant_id:
            return None
        address, port = "", ports.places()
        if port is not None and row.address_id is not None:
            address = port.label(db, tenant_id, str(row.address_id)) or ""
        refs = tuple(str(r) for r in (row.id, row.subscription_id) if r)
        customer = str(row.customer_id) if row.customer_id else None
        return refs, customer, address, row.device_ref or ""


__all__ = ["EndedServices"]
