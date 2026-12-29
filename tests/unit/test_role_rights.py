"""Which role has which right: the one answer, the commands, the Super
administrator. The migration's copy and the row rules need PostgreSQL."""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_kernel import access_holds, role_rights
from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.audit_actions import AuditActionRegistry, install_audit_actions
from dotmac_kernel.models import (
    Party,
    PartyRoleGrant,
    PartyRoleGrantHistory,
    PartyType,
    Role,
    RoleRight,
    Tenant,
)
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.permissions import (
    SUPER_ROLE,
    PermissionCatalogue,
    PermissionSpec,
    install_permissions,
)
from dotmac_staff_workspace.access.people import grantable_codes
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.process_catalogues import restored_process_catalogues

_SPECS = (
    PermissionSpec(role_rights.MANAGE_ROLES, sensitive=True),
    PermissionSpec(role_rights.GIVE_ROLES, sensitive=True),
    PermissionSpec("probe.see"),
    PermissionSpec("probe.change", opens=("probe.see",), default_roles=("clerk",)),
    PermissionSpec("probe.secret", held_by_nobody=True),
    PermissionSpec(
        "probe.outside",
        sensitive=True,
        default_roles=("probe.outside",),
        audience="customer",
    ),
)


def _install(*more: PermissionSpec) -> None:
    probe = ModuleManifest(code="probe", version="1", permissions=(*_SPECS, *more))
    install_permissions(PermissionCatalogue.from_manifests([probe]))


@pytest.fixture(autouse=True)
def _catalogues() -> Iterator[None]:
    with restored_process_catalogues():
        install_audit_actions(AuditActionRegistry.from_manifests(()))
        _install()
        yield


def _role(db: Session, tenant: Tenant, slug: str) -> Role:
    role = db.scalar(select(Role).where(Role.tenant_id == tenant.id, Role.slug == slug))
    if role is None:
        role = Role(tenant_id=tenant.id, slug=slug, name=slug)
        db.add(role)
        db.flush()
    return role


def _person(db: Session, tenant: Tenant, *slugs: str) -> UUID:
    party = Party(
        tenant_id=tenant.id, party_type=PartyType.person, display_name="Test Person"
    )
    db.add(party)
    db.flush()
    for slug in slugs:
        db.add(
            PartyRoleGrant(
                tenant_id=tenant.id,
                party_id=party.id,
                role_id=_role(db, tenant, slug).id,
            )
        )
    db.flush()
    return party.id


def _give(
    db: Session, tenant: Tenant, slug: str, code: str, actor: UUID, why: str = ""
):
    return role_rights.give_right(
        db,
        tenant_id=tenant.id,
        role_id=_role(db, tenant, slug).id,
        code=code,
        actor_party_id=actor,
        reason=why,
    )


def test_a_new_role_holds_what_its_name_held_before(
    db: Session, tenant_row: Tenant
) -> None:
    for slug in ("admin", "clerk", "somebody_new"):
        _role(db, tenant_row, slug)
        before = {
            spec.code
            for spec in _SPECS
            if slug in role_rights.active_permissions().require(spec.code).default_roles
        }
        assert role_rights.codes_of_roles(db, tenant_row.id, (slug,)) == before
    assert "probe.secret" not in role_rights.codes_of_roles(
        db, tenant_row.id, ("admin", "clerk")
    )


def test_after_the_start_only_the_rows_count(db: Session, tenant_row: Tenant) -> None:
    boss = _person(db, tenant_row, "admin")
    clerk = _person(db, tenant_row, "clerk")
    assert role_rights.holds(db, tenant_row.id, clerk, "probe.see")  # opened
    assert role_rights.take_right(
        db,
        tenant_id=tenant_row.id,
        role_id=_role(db, tenant_row, "clerk").id,
        code="probe.change",
        actor_party_id=boss,
    )
    assert not role_rights.holds(db, tenant_row.id, clerk, "probe.change")
    assert not role_rights.holds(db, tenant_row.id, clerk, "probe.see")
    assert "clerk" not in role_rights.roles_with(db, tenant_row.id, "probe.change")


def test_a_role_made_on_screen_holds_what_it_is_given(
    db: Session, tenant_row: Tenant
) -> None:
    boss = _person(db, tenant_row, "admin")
    helper = _person(db, tenant_row, "helper")
    assert _give(db, tenant_row, "helper", "probe.change", boss)
    assert not _give(db, tenant_row, "helper", "probe.change", boss)
    assert role_rights.holds(db, tenant_row.id, helper, "probe.see")
    assert "helper" in role_rights.roles_with(db, tenant_row.id, "probe.see")


def test_a_waiting_right_needs_a_reason_and_is_recorded(
    db: Session, tenant_row: Tenant
) -> None:
    boss = _person(db, tenant_row, "admin", SUPER_ROLE)
    with pytest.raises(role_rights.RoleRightsRefusal):
        _give(db, tenant_row, "helper", "probe.secret", boss)
    assert _give(db, tenant_row, "helper", "probe.secret", boss, "month end")
    event = db.scalar(
        select(AuditEvent).where(AuditEvent.action == "access.role_right_given")
    )
    assert event is not None and event.details["reason"] == "month end"


def test_nobody_gives_without_managing_roles(db: Session, tenant_row: Tenant) -> None:
    clerk = _person(db, tenant_row, "clerk")
    with pytest.raises(role_rights.RoleRightsRefusal):
        _give(db, tenant_row, "clerk", "probe.see", clerk)


def test_an_outsiders_right_is_given_to_no_staff_role(
    db: Session, tenant_row: Tenant
) -> None:
    boss = _person(db, tenant_row, "admin", SUPER_ROLE)
    with pytest.raises(role_rights.RoleRightsRefusal):
        _give(db, tenant_row, "helper", "probe.outside", boss, "why")


def test_the_super_administrator_has_every_right_without_rows(
    db: Session, tenant_row: Tenant
) -> None:
    person = _person(db, tenant_row, SUPER_ROLE)
    for code in ("probe.see", "probe.change", "probe.secret", role_rights.GIVE_ROLES):
        assert role_rights.holds(db, tenant_row.id, person, code)
        assert SUPER_ROLE in role_rights.roles_with(db, tenant_row.id, code)
    assert not role_rights.holds(db, tenant_row.id, person, "probe.outside")
    assert SUPER_ROLE in role_rights.sensitive_roles(db, tenant_row.id)
    role = _role(db, tenant_row, SUPER_ROLE)
    assert not list(db.scalars(select(RoleRight).where(RoleRight.role_id == role.id)))
    _install(PermissionSpec("probe.later", held_by_nobody=True))
    assert role_rights.holds(db, tenant_row.id, person, "probe.later")


def test_the_super_role_is_never_ticked(db: Session, tenant_row: Tenant) -> None:
    person = _person(db, tenant_row, SUPER_ROLE)
    with pytest.raises(role_rights.RoleRightsRefusal):
        _give(db, tenant_row, SUPER_ROLE, "probe.see", person)


def test_the_last_super_administrator_is_never_held(
    db: Session, tenant_row: Tenant
) -> None:
    only = _person(db, tenant_row, SUPER_ROLE)
    other = _person(db, tenant_row, "admin")
    with pytest.raises(access_holds.HoldRefused):  # not one of them
        access_holds.place(
            db,
            tenant_id=tenant_row.id,
            party_id=only,
            read_only=False,
            reason="test",
            actor_party_id=other,
        )
    with pytest.raises(access_holds.HoldRefused):  # the last one
        access_holds.place(
            db,
            tenant_id=tenant_row.id,
            party_id=only,
            read_only=False,
            reason="test",
            actor_party_id=only,
        )


def test_the_last_administrator_keeps_managing_roles(
    db: Session, tenant_row: Tenant
) -> None:
    boss = _person(db, tenant_row, "admin")
    with pytest.raises(role_rights.LastAdministratorRefusal):
        role_rights.take_right(
            db,
            tenant_id=tenant_row.id,
            role_id=_role(db, tenant_row, "admin").id,
            code=role_rights.MANAGE_ROLES,
            actor_party_id=boss,
        )
    assert role_rights.holds(db, tenant_row.id, boss, role_rights.MANAGE_ROLES)


def test_staff_starts_without_the_door_and_is_given_once(
    db: Session, tenant_row: Tenant
) -> None:
    _install(
        PermissionSpec("staff_workspace.access", default_roles=("admin", "staff")),
        PermissionSpec("web.portal.staff.access"),
    )
    person = _person(db, tenant_row)
    give = {"tenant_id": tenant_row.id, "party_id": person, "road": "test"}
    assert role_rights.give_staff(db, **give)
    assert not role_rights.give_staff(db, **give)
    assert role_rights.held_codes(db, tenant_row.id, person) == {
        "staff_workspace.access"
    }


def test_an_organisation_is_not_staff(db: Session, tenant_row: Tenant) -> None:
    party = Party(
        tenant_id=tenant_row.id,
        party_type=PartyType.organization,
        display_name="Company",
    )
    db.add(party)
    db.flush()
    with pytest.raises(role_rights.RoleRightsRefusal):
        role_rights.give_staff(
            db, tenant_id=tenant_row.id, party_id=party.id, road="test"
        )


def test_a_key_skips_a_right_no_module_declares(
    db: Session, tenant_row: Tenant
) -> None:
    _install(PermissionSpec("probe.read", default_roles=("clerk",)))
    person = _person(db, tenant_row, "clerk")
    _install()
    actor = db.get(Party, person)
    assert grantable_codes(db, tenant_row, actor) == []


def test_leaving_ends_the_roles_of_staff_once_and_keeps_the_outsiders(
    db: Session, tenant_row: Tenant
) -> None:
    person = _person(db, tenant_row, "staff")
    for slug, code in (("clerk", "probe.change"), ("shopper", "probe.outside")):
        role = _role(db, tenant_row, slug)
        db.add(
            PartyRoleGrant(tenant_id=tenant_row.id, party_id=person, role_id=role.id)
        )
        if not role_rights._stored(db, tenant_row.id, role.id, code):
            db.add(RoleRight(tenant_id=tenant_row.id, role_id=role.id, code=code))
    db.flush()
    take = {"tenant_id": tenant_row.id, "party_id": person, "why": "left"}

    assert role_rights.take_staff(db, **take)
    assert not role_rights.take_staff(db, **take)
    assert role_rights.role_slugs(db, tenant_row.id, person) == ["shopper"]
    event = db.scalar(
        select(AuditEvent).where(AuditEvent.action == "access.staff_taken")
    )
    assert event.details["roles"] == ["clerk", "staff"]
    ended = db.execute(
        select(PartyRoleGrantHistory.role_slug, PartyRoleGrantHistory.job)
        .where(PartyRoleGrantHistory.party_id == person)
        .order_by(PartyRoleGrantHistory.role_slug)
    ).all()
    assert [tuple(row) for row in ended] == [
        (slug, "role_rights.take_staff") for slug in ("clerk", "staff")
    ]


def test_the_last_super_administrator_is_never_taken_off_staff(
    db: Session, tenant_row: Tenant
) -> None:
    boss = _person(db, tenant_row, SUPER_ROLE)
    with pytest.raises(role_rights.RoleRightsRefusal):
        role_rights.take_staff(db, tenant_id=tenant_row.id, party_id=boss, why="left")
    with pytest.raises(role_rights.LastAdministratorRefusal):
        role_rights.take_staff(
            db,
            tenant_id=tenant_row.id,
            party_id=boss,
            why="left",
            actor_party_id=boss,
        )
