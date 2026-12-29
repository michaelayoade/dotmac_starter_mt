"""Which suppliers, and whose people, a portal may still let in, and who of them
may be planned a visit.

The supplier contract and "do not buy from" decide; there is no second flag.
"""

from __future__ import annotations

from datetime import date
from typing import Any
from uuid import UUID

from dotmac_kernel.models import Party, PartyType, PortalAccess
from dotmac_kernel.web_surfaces import INSTALLER
from sqlalchemy import Select, distinct, exists, func, or_, select
from sqlalchemy.orm import Session

from dotmac_procurement.contracts import VendorPersonStatus
from dotmac_procurement.models import (
    SupplierContract,
    SupplierContractStatus,
    SupplierStop,
    VendorPerson,
)


def contracted(today: date) -> Select[Any]:
    """Parties with a running contract, no stop and not switched off. A person
    working alone is their own supplier."""
    running = exists().where(
        SupplierContract.tenant_id == Party.tenant_id,
        SupplierContract.supplier == Party.id,
        SupplierContract.status == SupplierContractStatus.ACTIVE,
        SupplierContract.starts_on <= today,
        SupplierContract.ends_on >= today,
    )
    stopped = exists().where(
        SupplierStop.tenant_id == Party.tenant_id,
        SupplierStop.supplier == Party.id,
        SupplierStop.active.is_(True),
    )
    return select(Party.id).where(Party.is_active.is_(True), running, ~stopped)


def suppliers_of(person_id: UUID) -> Select[Any]:
    """The suppliers the person belongs to: the vendor's people are the list."""
    return select(VendorPerson.supplier_id).where(
        VendorPerson.person_id == person_id,
        VendorPerson.status == VendorPersonStatus.ACTIVE,
    )


def firms(person_id: UUID, today: date) -> Select[Any]:
    """The contractors the person belongs to who are let in today."""
    return select(Party.id).where(
        Party.id.in_(suppliers_of(person_id)), Party.id.in_(contracted(today))
    )


def works_for_a_supplier(person_id: UUID, today: date) -> Any:
    """A contractor of their own, or through one let in."""
    return or_(
        contracted(today).where(Party.id == person_id).exists(),
        firms(person_id, today).exists(),
    )


def may_do_visits(tenant_id: UUID, day: date) -> Select[Any]:
    """The persons who may be planned a visit for that day: a running contract of
    their own, or an active person of a supplier with one, not stopped or
    switched off, and with a live contractor sign-in. The portal tick is not
    asked: it lets somebody in for quotes, orders and bills, not for visits."""
    theirs = select(VendorPerson.person_id).where(
        VendorPerson.tenant_id == tenant_id,
        VendorPerson.status == VendorPersonStatus.ACTIVE,
        VendorPerson.supplier_id.in_(contracted(day)),
    )
    signed_in = select(PortalAccess.party_id).where(
        PortalAccess.tenant_id == tenant_id,
        PortalAccess.audience == INSTALLER,
        PortalAccess.is_active.is_(True),
    )
    return select(Party.id).where(
        Party.tenant_id == tenant_id,
        Party.party_type == PartyType.person,
        Party.is_active.is_(True),
        or_(Party.id.in_(contracted(day)), Party.id.in_(theirs)),
        Party.id.in_(signed_in),
    )


class OutsideInstallers:
    """The entry of ``work_orders.outside_installers``: names only, no contract,
    supplier number or address."""

    def people(
        self, db: Session, tenant_id: UUID, day: date
    ) -> list[tuple[UUID, str, str]]:
        """``(person, name, supplier)`` by name; the supplier is "" for somebody
        with a contract of their own."""
        found = db.execute(
            select(Party.id, Party.display_name)
            .where(Party.id.in_(may_do_visits(tenant_id, day)))
            .order_by(Party.display_name, Party.id)
        ).all()
        out = []
        for person, name in found:
            own = db.scalar(contracted(day).where(Party.id == person))
            names = (
                []
                if own is not None
                else db.scalars(
                    select(Party.display_name)
                    .where(Party.id.in_(firms(person, day)))
                    .order_by(Party.display_name)
                ).all()
            )
            out.append((person, name, ", ".join(names)))
        return out

    def why_not(self, db: Session, tenant_id: UUID, person: UUID, day: date) -> str:
        """What speaks against a contractor already on a visit; "" for one who
        may do it, and for somebody who is no contractor at all."""
        allowed = may_do_visits(tenant_id, day).where(Party.id == person)
        if db.scalar(allowed) is not None:
            return ""
        vendors = select(VendorPerson.supplier_id).where(
            VendorPerson.tenant_id == tenant_id, VendorPerson.person_id == person
        )
        contracts = select(SupplierContract.id).where(
            SupplierContract.tenant_id == tenant_id,
            SupplierContract.supplier == person,
        )
        if db.scalar(select(or_(vendors.exists(), contracts.exists()))) is not True:
            return ""
        stopped = select(SupplierStop.supplier).where(
            SupplierStop.tenant_id == tenant_id,
            SupplierStop.active.is_(True),
            or_(SupplierStop.supplier == person, SupplierStop.supplier.in_(vendors)),
        )
        running = select(SupplierContract.id).where(
            SupplierContract.tenant_id == tenant_id,
            or_(
                SupplierContract.supplier == person,
                SupplierContract.supplier.in_(
                    suppliers_of(person).where(VendorPerson.tenant_id == tenant_id)
                ),
            ),
            SupplierContract.status == SupplierContractStatus.ACTIVE,
            SupplierContract.starts_on <= day,
            SupplierContract.ends_on >= day,
        )
        active = db.scalar(select(Party.is_active).where(Party.id == person))
        if not active or db.scalar(select(stopped.exists())):
            return "Not to be used"
        if not db.scalar(select(running.exists())):
            return "No running contract on that day"
        return "Has no sign-in as a contractor"


def only_people_of(suppliers: Any) -> Select[Any]:
    """The people of these suppliers who never belonged to another one, ended
    rows counted, and never had a contract of their own: what somebody did
    elsewhere is not theirs to see."""
    single = (
        select(VendorPerson.person_id)
        .group_by(VendorPerson.person_id)
        .having(func.count(distinct(VendorPerson.supplier_id)) == 1)
    )
    own = select(SupplierContract.supplier)
    return select(VendorPerson.person_id).where(
        VendorPerson.supplier_id.in_(suppliers),
        VendorPerson.status == VendorPersonStatus.ACTIVE,
        VendorPerson.person_id.in_(single),
        VendorPerson.person_id.not_in(own),
    )


def ticked(person_id: UUID) -> Select[Any]:
    """Ticked "Sees it in the portal": let in for quotes, orders and bills,
    also before there is a contract."""
    return suppliers_of(person_id).where(
        VendorPerson.portal.is_(True),
        VendorPerson.supplier_id.in_(select(Party.id).where(Party.is_active.is_(True))),
    )


__all__ = [
    "OutsideInstallers",
    "contracted",
    "firms",
    "may_do_visits",
    "only_people_of",
    "suppliers_of",
    "ticked",
    "works_for_a_supplier",
]
