"""Nobody is read a file from before the record's right is asked, pickers of
colleagues offer staff, and Super administrator holds what nobody else does."""

from __future__ import annotations

import asyncio

import pytest
from dotmac_banking.manifest import module as banking
from dotmac_kernel import employment, role_rights
from dotmac_kernel.models import Party, PartyRoleGrant, PartyType, Role, Tenant
from dotmac_kernel.permissions import (
    SUPER_ROLE,
    PermissionCatalogue,
    install_permissions,
)
from dotmac_staff_workspace import list_ops
from sqlalchemy import select
from sqlalchemy.orm import Session


def test_no_file_is_read_from_somebody_without_the_right() -> None:
    # ``object()`` has no form: reading it would fail
    assert asyncio.run(list_ops._upload_if(object(), allowed=False)) == b""


def test_colleagues_are_staff_only(db: Session, tenant_row: Tenant) -> None:
    staff = Role(tenant_id=tenant_row.id, slug="staff", name="Staff")
    db.add(staff)
    db.flush()
    found = []
    for name in ("Colleague", "Customer"):
        party = Party(
            tenant_id=tenant_row.id,
            party_type=PartyType.person,
            display_name=name,
            email=f"{name.lower()}@example.com",
        )
        db.add(party)
        db.flush()
        found.append(party)
    db.add(
        PartyRoleGrant(tenant_id=tenant_row.id, party_id=found[0].id, role_id=staff.id)
    )
    db.flush()

    rows = db.execute(role_rights.current_staff(db, tenant_row.id)).all()

    assert [name for _, name in rows] == ["Colleague"]


def test_the_employed_are_offered_with_a_sign_in_or_without(
    db: Session, tenant_row: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker = Party(
        tenant_id=tenant_row.id,
        party_type=PartyType.person,
        display_name="No login",
    )
    db.add(worker)
    db.flush()
    road = employment.EmploymentRoad(
        lambda db, tenant_id: select(Party.id).where(Party.id == worker.id),
        module="kernel",
    )
    monkeypatch.setattr(employment, "_ROAD", [road])
    monkeypatch.setattr(role_rights, "employment_road", lambda: road)

    rows = db.execute(role_rights.employed_people(db, tenant_row.id)).all()

    assert [name for _, name in rows] == ["No login"]


def test_super_administrator_holds_the_right_nobody_else_is_given(
    db: Session, tenant_row: Tenant
) -> None:
    install_permissions(PermissionCatalogue.from_manifests([banking]))
    code = "banking.bank_payment.all_private"

    assert code in role_rights.codes_of_roles(db, tenant_row.id, [SUPER_ROLE])
    assert code not in role_rights.codes_of_roles(db, tenant_row.id, ["admin"])
