"""A Super administrator who leaves is not closed, and it is not silent.
That the outside provider gives no role back: tests/unit/test_staff_provider.py."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from dotmac_kernel.lists import STAFF, ListContext
from dotmac_kernel.models import (
    Party,
    PartyRoleGrant,
    PartyType,
    Role,
    Tenant,
)
from dotmac_kernel.permissions import SUPER_ROLE
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_people import people_leaver
from sqlalchemy.orm import Session


def _person(db: Session, tenant: Tenant, *slugs: str):
    party = Party(
        tenant_id=tenant.id, party_type=PartyType.person, display_name="Test Person"
    )
    db.add(party)
    db.flush()
    for slug in slugs:
        role = Role(tenant_id=tenant.id, slug=slug, name=slug)
        db.add(role)
        db.flush()
        db.add(PartyRoleGrant(tenant_id=tenant.id, party_id=party.id, role_id=role.id))
    db.flush()
    return party.id


def _ctx(db: Session, tenant: Tenant) -> ListContext:
    return ListContext(db, tenant.id, None, "", datetime.now(UTC), audience=STAFF)


def test_the_leavers_page_and_the_others_are_told(
    db: Session, tenant_row: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    told: list[dict] = []
    monkeypatch.setattr(
        people_leaver,
        "raise_notice",
        stand_in(people_leaver.raise_notice, lambda *_a, **said: told.append(said)),
    )
    leaver = _person(db, tenant_row, SUPER_ROLE)
    other = _person(db, tenant_row)
    held = db.query(Role).filter_by(tenant_id=tenant_row.id, slug=SUPER_ROLE).one()
    db.add(PartyRoleGrant(tenant_id=tenant_row.id, party_id=other, role_id=held.id))
    db.flush()
    assert people_leaver._owing(_ctx(db, tenant_row), leaver)
    people_leaver._stuck(db, tenant_row.id, leaver, uuid4())
    assert told[0]["audiences"] == {"super_administrators": [other]}
    assert not people_leaver._owing(_ctx(db, tenant_row), _person(db, tenant_row))
