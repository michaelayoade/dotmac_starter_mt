"""Who belongs to which vendor, read at the moment it matters."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.display import company_day
from sqlalchemy import exists, func, or_, select
from sqlalchemy.orm import Session, aliased

from dotmac_procurement.contracts import VendorPersonStatus
from dotmac_procurement.models import SourcingEvent, SourcingInvitation, VendorPerson

OWN_VENDOR: Final = "You belong to this vendor, so another person has to do this."


def vendors_of(person_id: UUID) -> Any:
    """The vendors a person acts for, as a selection: asked on every request."""
    return select(VendorPerson.supplier_id).where(
        VendorPerson.person_id == person_id,
        VendorPerson.status == VendorPersonStatus.ACTIVE,
    )


def _belongs(member: Any, since: Any) -> Any:
    """Belongs now, or did when ``since`` was: ending one's own membership to
    decide and coming back changes nothing."""
    active = member.status == VendorPersonStatus.ACTIVE
    return active if since is None else or_(active, member.ended_at >= since)


def requests_of(person_id: UUID) -> Any:
    """The quote requests a person has a stake in: their vendor, or they
    themselves, was asked."""
    asked, request = aliased(SourcingInvitation), aliased(SourcingEvent)
    member = aliased(VendorPerson)
    out = func.coalesce(request.opens_at, request.created_at)
    return (
        select(asked.event_id)
        .join(
            request,
            (request.tenant_id == asked.tenant_id) & (request.id == asked.event_id),
        )
        .where(
            or_(
                asked.supplier_party_id == person_id,
                exists(
                    select(member.id).where(
                        member.tenant_id == asked.tenant_id,
                        member.supplier_id == asked.supplier_party_id,
                        member.person_id == person_id,
                        _belongs(member, out),
                    )
                ),
            )
        )
    )


def own_vendor(
    db: Session,
    tenant_id: UUID,
    person: str | UUID,
    supplier_id: UUID | None,
    since: datetime | None = None,
) -> str | None:
    """Why this person may not decide about this vendor's work, or nothing.
    ``since``: when what is decided about began."""
    if supplier_id is None:
        return None
    if str(person) == str(supplier_id):
        return OWN_VENDOR
    found = db.scalar(
        select(VendorPerson.id).where(
            VendorPerson.tenant_id == tenant_id,
            VendorPerson.supplier_id == supplier_id,
            VendorPerson.person_id == UUID(str(person)),
            _belongs(VendorPerson, since),
        )
    )
    return OWN_VENDOR if found else None


class MembersOn:
    """``payables.supplier_members``: the vendors a person was one of the people
    of on a day."""

    def members_on(
        self, db: Session, tenant_id: UUID, person_id: UUID, day: date
    ) -> list[UUID]:
        rows = db.scalars(
            select(VendorPerson).where(
                VendorPerson.tenant_id == tenant_id,
                VendorPerson.person_id == person_id,
            )
        )
        return [
            row.supplier_id
            for row in rows
            if company_day(db, tenant_id, row.created_at) <= day
            and (
                row.status == VendorPersonStatus.ACTIVE
                or (
                    row.ended_at is not None
                    and company_day(db, tenant_id, row.ended_at) >= day
                )
            )
        ]
