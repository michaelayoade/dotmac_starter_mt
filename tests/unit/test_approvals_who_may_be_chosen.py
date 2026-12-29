"""Who an approval may be delegated or reassigned to: current staff who may
open approvals, never every person of the company."""

from __future__ import annotations

from types import SimpleNamespace

from dotmac_approvals import lists
from dotmac_approvals.manifest import module as approvals
from dotmac_kernel.models import Party, PartyRoleGrant, PartyType, Role, Tenant
from dotmac_kernel.permissions import PermissionCatalogue, install_permissions
from sqlalchemy.orm import Session


def _person(db: Session, tenant: Tenant, name: str, role: Role | None = None):
    party = Party(
        tenant_id=tenant.id,
        party_type=PartyType.person,
        display_name=name,
        email=f"{name.lower()}@example.com",
    )
    db.add(party)
    db.flush()
    if role is not None:
        db.add(PartyRoleGrant(tenant_id=tenant.id, party_id=party.id, role_id=role.id))
        db.flush()
    return party


def test_only_staff_who_may_open_approvals_are_offered(
    db: Session, tenant_row: Tenant
) -> None:
    install_permissions(PermissionCatalogue.from_manifests([approvals]))
    staff = Role(tenant_id=tenant_row.id, slug="staff", name="Staff")
    outsider = Role(tenant_id=tenant_row.id, slug="customer", name="Customer")
    db.add_all([staff, outsider])
    db.flush()
    colleague = _person(db, tenant_row, "Colleague", staff)
    customer = _person(db, tenant_row, "Customer", outsider)
    contact = _person(db, tenant_row, "Contact")
    ctx = SimpleNamespace(db=db, tenant_id=tenant_row.id)

    assert lists.person_options(ctx) == [(str(colleague.id), "Colleague")]
    assert lists.may_be_chosen(ctx, colleague.id)
    assert not lists.may_be_chosen(ctx, customer.id)
    assert not lists.may_be_chosen(ctx, contact.id)
