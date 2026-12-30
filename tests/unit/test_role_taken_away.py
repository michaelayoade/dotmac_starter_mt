"""A role can be taken away, and the last Super administrator can't lose theirs.

Two protections each wanted the innermost savepoint, so taking any role was
refused. test_identity_admin asks the same on PostgreSQL.
"""

from __future__ import annotations

from uuid import UUID

import pytest
from dotmac_kernel import identity_admin
from dotmac_kernel.models import Party, PartyRoleGrant, PartyType, Role, Tenant
from dotmac_kernel.permissions import SUPER_ROLE
from dotmac_kernel.transactions import conflict_savepoint
from sqlalchemy import select
from sqlalchemy.orm import Session


def _role(db: Session, tenant: Tenant, slug: str) -> UUID:
    role = Role(tenant_id=tenant.id, slug=slug, name=slug)
    db.add(role)
    db.flush()
    return role.id


def _holder(db: Session, tenant: Tenant, *roles: UUID) -> UUID:
    party = Party(
        tenant_id=tenant.id, party_type=PartyType.person, display_name="Made Up"
    )
    db.add(party)
    db.flush()
    for role in roles:
        db.add(PartyRoleGrant(tenant_id=tenant.id, party_id=party.id, role_id=role))
    db.flush()
    return party.id


def _held(db: Session, person: UUID) -> set[UUID]:
    return set(
        db.scalars(
            select(PartyRoleGrant.role_id).where(PartyRoleGrant.party_id == person)
        )
    )


def _take(db: Session, tenant: Tenant, person: UUID, role: UUID, by: UUID) -> None:
    with conflict_savepoint(db):
        identity_admin.lock_parties(db, tenant_id=tenant.id, party_ids=(person,))
        grants = identity_admin.lock_grants(
            db, tenant_id=tenant.id, party_ids=(person,)
        )
        identity_admin.remove_grants(
            db,
            tenant_id=tenant.id,
            party_id=person,
            expected=tuple(grant for grant in grants if grant.role_id == role),
            super_actor_id=by,
            ended_by=by,
        )


def test_one_role_is_taken_and_the_other_kept(db: Session, tenant_row: Tenant) -> None:
    highest, first, second = (
        _role(db, tenant_row, slug) for slug in (SUPER_ROLE, "made_up", "other")
    )
    boss = _holder(db, tenant_row, highest)
    clerk = _holder(db, tenant_row, first, second)
    _take(db, tenant_row, clerk, first, boss)
    assert _held(db, clerk) == {second}
    assert _held(db, boss) == {highest}


def test_the_last_super_administrator_keeps_the_role(
    db: Session, tenant_row: Tenant
) -> None:
    highest = _role(db, tenant_row, SUPER_ROLE)
    boss = _holder(db, tenant_row, highest)
    with pytest.raises(identity_admin.IdentityAdminRefusal, match="nobody to"):
        _take(db, tenant_row, boss, highest, boss)
    assert _held(db, boss) == {highest}
