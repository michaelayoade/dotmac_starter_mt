"""Who holds a duty now: the person or the role's people, else the manager,
else nobody."""

from __future__ import annotations

from uuid import UUID

from dotmac_kernel.models import PartyRoleGrant, Role
from dotmac_kernel.person_now import person_now
from dotmac_kernel.web_surfaces import STAFF
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_compliance_reporting.models import ReportingObligation
from dotmac_compliance_reporting.proofs import manager_of


def works(db: Session, tenant_id: UUID, person_id: UUID) -> bool:
    return person_now(db, tenant_id, person_id, STAFF) is not None


def working_manager(db: Session, tenant_id: UUID, person_id: UUID) -> UUID | None:
    found = manager_of(db, tenant_id, person_id)
    if found is None or found == person_id or not works(db, tenant_id, found):
        return None
    return found


def holders(db: Session, tenant_id: UUID, duty: ReportingObligation) -> set[UUID]:
    """Empty: nobody holds it."""
    person = duty.responsible_party_id
    if person is not None:
        if works(db, tenant_id, person):
            return {person}
        manager = working_manager(db, tenant_id, person)
        return set() if manager is None else {manager}
    if duty.responsible_role is None:
        return set()
    members = db.scalars(
        select(PartyRoleGrant.party_id)
        .join(
            Role,
            (Role.id == PartyRoleGrant.role_id)
            & (Role.tenant_id == PartyRoleGrant.tenant_id),
        )
        .where(Role.tenant_id == tenant_id, Role.slug == duty.responsible_role)
    ).all()
    return {member for member in members if works(db, tenant_id, member)}


def unheld(db: Session, tenant_id: UUID) -> list[ReportingObligation]:
    """Active duties nobody holds."""
    duties = db.scalars(
        select(ReportingObligation)
        .where(
            ReportingObligation.tenant_id == tenant_id,
            ReportingObligation.active.is_(True),
        )
        .order_by(ReportingObligation.code)
    )
    return [duty for duty in duties if not holders(db, tenant_id, duty)]
