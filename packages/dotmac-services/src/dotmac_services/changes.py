"""What services answers when a change of one of them is asked for and carried
out: whose it is, what it waits for, and the move to a new address."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_services import ports
from dotmac_services.contracts import CauseKind, ServiceStatus
from dotmac_services.models import ServiceInstance
from dotmac_services.running import (
    charged_elsewhere,
    current_name,
    get_service,
    moved,
    open_causes,
)

_HELD = {
    CauseKind.HOLD: "Waiting: held by staff",
    CauseKind.NOT_PAID: "Waiting: payment due",
    CauseKind.BREACH: "Waiting: terms of service",
}


class ForChanges:
    def service_of(
        self, db: Session, tenant_id: UUID, customer_id: UUID, said: str
    ) -> tuple[UUID, str] | None:
        rows = db.scalars(
            select(ServiceInstance).where(
                ServiceInstance.tenant_id == tenant_id,
                ServiceInstance.customer_id == customer_id,
                ServiceInstance.status != ServiceStatus.TERMINATED,
            )
        ).all()
        if said:  # picked from their own (its id), or typed by staff (its name)
            wanted = said.casefold()
            rows = [
                r
                for r in rows
                if str(r.id) == said or (r.label or "").casefold() == wanted
            ]
        if len(rows) != 1:
            return None
        return rows[0].id, rows[0].label or str(rows[0].id)

    def own_services(
        self, db: Session, tenant_id: UUID, accounts: Any
    ) -> list[tuple[UUID, str]]:
        rows = db.scalars(
            select(ServiceInstance)
            .where(
                ServiceInstance.tenant_id == tenant_id,
                ServiceInstance.customer_id.in_(accounts),
                ServiceInstance.status != ServiceStatus.TERMINATED,
            )
            .order_by(ServiceInstance.label, ServiceInstance.id)
        )
        return [(row.id, row.label or "Service") for row in rows]

    def own_places(
        self, db: Session, tenant_id: UUID, accounts: Any
    ) -> list[tuple[str, str]]:
        port = ports.places()
        return [] if port is None else list(port.of_accounts(db, tenant_id, accounts))

    def subscription_of(
        self, db: Session, tenant_id: UUID, service_id: UUID
    ) -> UUID | None:
        return get_service(db, tenant_id, service_id).subscription_id

    def charged_elsewhere(
        self, db: Session, tenant_id: UUID, service_id: UUID, *, hold: bool = False
    ) -> bool:
        subscription = get_service(db, tenant_id, service_id).subscription_id
        if hold:
            self.hold_subscription(db, tenant_id, service_id)
        return charged_elsewhere(db, tenant_id, subscription)

    def hold_subscription(self, db: Session, tenant_id: UUID, service_id: UUID) -> None:
        subscription = get_service(db, tenant_id, service_id).subscription_id
        if subscription is not None and ports.subscribed():
            ports.subscriptions().hold(db, tenant_id, subscription)

    def owner_of(self, db: Session, tenant_id: UUID, service_id: UUID) -> UUID | None:
        return get_service(db, tenant_id, service_id).customer_id

    def held_because(self, db: Session, tenant_id: UUID, service_id: UUID) -> str:
        said = {
            _HELD[cause.kind]
            for cause in open_causes(db, tenant_id, service_id)
            if cause.kind in _HELD
        }
        return ", ".join(sorted(said))

    def is_at(
        self, db: Session, tenant_id: UUID, service_id: UUID, address_id: str
    ) -> bool:
        return str(get_service(db, tenant_id, service_id).address_id) == address_id

    def hold(
        self,
        db: Session,
        tenant_id: UUID,
        service_id: UUID,
        holder: UUID,
        new_site: UUID,
    ) -> str:
        fixed = ports.addresses()
        if fixed is None:
            return ""
        return fixed.hold(db, tenant_id, service_id, holder, new_site)

    def free(self, db: Session, tenant_id: UUID, holder: UUID) -> None:
        fixed = ports.addresses()
        if fixed is not None:
            fixed.free(db, tenant_id, holder)

    def people(self, db: Session, tenant_id: UUID, customer_id: UUID) -> list[UUID]:
        return list(ports.people_of(db, tenant_id, customer_id))

    def label_of(self, db: Session, tenant_id: UUID, service_id: UUID) -> str:
        row = get_service(db, tenant_id, service_id)
        return current_name(db, row) or "Service"

    def connection(
        self, db: Session, tenant_id: UUID, service_id: UUID
    ) -> tuple[str | None, int | None]:
        row = get_service(db, tenant_id, service_id)
        return row.device_ref, row.vlan

    def sites(self, db: Session, tenant_id: UUID) -> list[tuple[str, str]]:
        fixed = ports.addresses()
        return [] if fixed is None else list(fixed.sites(db, tenant_id))

    def address_after(
        self, db: Session, tenant_id: UUID, service_id: UUID, new_site: UUID | None
    ) -> str | None:
        """What becomes of the fixed address; None where the new place's network
        has to be said first."""
        fixed = ports.addresses()
        if fixed is None:
            return ""
        return fixed.after_move(db, tenant_id, service_id, new_site)

    def places(self, db: Session, tenant_id: UUID, words: str) -> list[tuple[str, str]]:
        port = ports.places()
        return [] if port is None else list(port.search(db, tenant_id, words))

    def place_label(self, db: Session, tenant_id: UUID, address_id: str) -> str | None:
        port = ports.places()
        return None if port is None else port.label(db, tenant_id, address_id)

    def place_of(
        self, db: Session, tenant_id: UUID, customer_id: UUID, address_id: str
    ) -> str | None:
        port = ports.places()
        if port is None:
            return None
        return port.of_customer(db, tenant_id, customer_id, address_id)

    def move(
        self,
        db: Session,
        tenant_id: UUID,
        service_id: UUID,
        *,
        address: str,
        new_site: UUID | None = None,
        confirmed_at: datetime,
        was_device: str | None = None,
        was_vlan: int | None = None,
        old_device: str | None = None,
        holder: UUID | None = None,
        actor_ref: str,
        now: datetime,
    ) -> str:
        """Already there: done. Otherwise once an installation has been recorded
        for the service since the move was agreed."""
        row = get_service(db, tenant_id, service_id)
        if row.address_id == UUID(address):
            return "Waiting: the service is at that address already"
        fixed = ports.addresses()
        if fixed is not None and new_site is not None:
            problem = fixed.relocate(
                db, tenant_id, service_id, row.customer_id, new_site, holder
            )
            if problem:
                return problem
        moved(
            db,
            tenant_id,
            service_id,
            was_device=was_device,
            was_vlan=was_vlan,
            old_device=old_device,
            served_from=None
            if fixed is None or new_site is None
            else fixed.site_name(db, tenant_id, new_site),
            address_id=UUID(address),
            actor_ref=actor_ref,
            now=now,
        )
        return ""


__all__ = ["ForChanges"]
