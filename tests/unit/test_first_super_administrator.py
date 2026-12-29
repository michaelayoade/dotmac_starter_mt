"""The first Super administrator: a new installation's first account, or the
one a server command names."""

from __future__ import annotations

import argparse
from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_kernel import role_rights, second_factor
from dotmac_kernel.audit_actions import AuditActionRegistry, install_audit_actions
from dotmac_kernel.models import (
    Party,
    PartyRoleGrant,
    PartyType,
    Role,
    Tenant,
    UserCredential,
)
from dotmac_kernel.permission_provisioning import catalogue_of_assembly
from dotmac_kernel.permissions import STAFF_ROLE, SUPER_ROLE, install_permissions
from dotmac_staff_workspace.manifest import module
from dotmac_staff_workspace.signin import first_administrator, server_commands
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.process_catalogues import restored_process_catalogues


@pytest.fixture(autouse=True)
def _catalogues() -> Iterator[None]:
    with restored_process_catalogues():
        install_audit_actions(AuditActionRegistry.from_manifests((module,)))
        install_permissions(catalogue_of_assembly("app.assembly:assembly"))
        yield


def _slugs(db: Session, party_id: UUID) -> set[str]:
    return set(
        db.scalars(
            select(Role.slug)
            .join(PartyRoleGrant, PartyRoleGrant.role_id == Role.id)
            .where(PartyRoleGrant.party_id == party_id)
        )
    )


def _person(db: Session, tenant: Tenant, email: str, *, signs_in: bool) -> UUID:
    party = Party(
        tenant_id=tenant.id,
        party_type=PartyType.person,
        display_name="Test Person",
        email=email,
    )
    db.add(party)
    db.flush()
    if signs_in:
        db.add(
            UserCredential(tenant_id=tenant.id, party_id=party.id, password_hash="x")
        )
        db.flush()
    return party.id


def _name(email: str, *, why: str = "go live", apply: bool = True):
    return argparse.Namespace(
        command="name-super-administrator", email=email, why=why, apply=apply
    )


def test_the_first_account_is_administrator_super_and_staff(db: Session) -> None:
    args = argparse.Namespace(
        organisation="first",
        organisation_name="First",
        email="one@example.com",
        first_name="One",
        last_name="Person",
        assembly="app.assembly:assembly",
        apply=True,
    )
    first_administrator.make(db, args)
    party_id = db.scalar(select(Party.id).where(Party.email == "one@example.com"))
    assert _slugs(db, party_id) == {"admin", SUPER_ROLE, STAFF_ROLE}


def test_the_command_names_only_the_first(db: Session, tenant_row: Tenant) -> None:
    one = _person(db, tenant_row, "one@example.com", signs_in=True)
    _person(db, tenant_row, "two@example.com", signs_in=True)
    server_commands.run(db, tenant_row, _name("one@example.com", apply=False))
    assert not role_rights.super_administrators(db, tenant_row.id)
    server_commands.run(db, tenant_row, _name("one@example.com"))
    assert role_rights.super_administrators(db, tenant_row.id) == {one}
    with pytest.raises(server_commands.Refused):
        server_commands.run(db, tenant_row, _name("two@example.com"))


def test_the_command_needs_a_reason_and_a_staff_sign_in(
    db: Session, tenant_row: Tenant
) -> None:
    _person(db, tenant_row, "one@example.com", signs_in=True)
    _person(db, tenant_row, "none@example.com", signs_in=False)
    for args in (
        _name("one@example.com", why=""),
        _name("none@example.com"),
    ):
        with pytest.raises(server_commands.Refused):
            server_commands.run(db, tenant_row, args)
    assert not role_rights.super_administrators(db, tenant_row.id)


def test_the_first_administrators_code_is_made_after_the_password(
    db: Session,
) -> None:
    """A code is bound to the password: one made before it never works."""
    said = first_administrator.make(
        db,
        argparse.Namespace(
            organisation="first",
            organisation_name="First",
            email="one@example.com",
            first_name="One",
            last_name="Person",
            assembly="app.assembly:assembly",
            apply=True,
        ),
    )
    tenant = db.scalar(select(Tenant).where(Tenant.slug == "first"))
    party_id = db.scalar(select(Party.id).where(Party.email == "one@example.com"))
    made = select(second_factor.SecondStepTicket.id).where(
        second_factor.SecondStepTicket.party_id == party_id
    )
    assert db.scalar(made) is None
    assert (
        "server_commands first enrolment-code --email one@example.com --apply "
        "--assembly app.assembly:assembly" in said
    )

    credential = UserCredential(
        tenant_id=tenant.id, party_id=party_id, password_hash="chosen"
    )
    db.add(credential)
    db.flush()
    printed = server_commands.run(
        db,
        tenant,
        argparse.Namespace(
            command="enrolment-code", email="one@example.com", apply=True
        ),
    )
    asked = {
        "tenant_id": tenant.id,
        "value": printed.rsplit(" ", 1)[1],
        "kinds": (second_factor.Ticket.ENROLMENT_CODE,),
    }
    assert second_factor.ticket(db, **asked) is not None

    credential.password_hash = "changed"
    db.flush()
    assert second_factor.ticket(db, **asked) is None
