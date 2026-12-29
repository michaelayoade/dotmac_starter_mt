"""Portal sign-in apart from staff, and what counts as an administrator."""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel import portal_auth, role_rights
from dotmac_kernel.deps import authorize_party
from dotmac_kernel.models import Party, PartyRoleGrant, PartyType, Role, Tenant
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.permissions import (
    PermissionCatalogue,
    PermissionSpec,
    install_permissions,
)
from dotmac_kernel.signed_in import SignedInPerson
from dotmac_kernel.web_surfaces import CUSTOMER, STAFF
from sqlalchemy.orm import Session

from tests.process_catalogues import restored_process_catalogues


@pytest.fixture(autouse=True)
def _catalogue() -> Iterator[None]:
    probe = ModuleManifest(
        code="probe",
        version="1",
        permissions=(
            PermissionSpec("probe.people.manage", sensitive=True),
            PermissionSpec(
                "probe.export", sensitive=True, default_roles=("probe.export",)
            ),
        ),
    )
    with restored_process_catalogues():
        install_permissions(PermissionCatalogue.from_manifests([probe]))
        yield


def test_a_single_export_right_makes_nobody_the_last_administrator(
    db: Session, tenant_row: Tenant
) -> None:
    people = {}
    for slug in ("probe.export", "admin"):
        party = Party(
            tenant_id=tenant_row.id, party_type=PartyType.person, display_name=slug
        )
        role = Role(tenant_id=tenant_row.id, slug=slug, name=slug)
        db.add_all([party, role])
        db.flush()
        db.add(
            PartyRoleGrant(tenant_id=tenant_row.id, party_id=party.id, role_id=role.id)
        )
        db.flush()
        people[slug] = party.id
    assert role_rights.administrators(db, tenant_row.id) == {people["admin"]}


def test_a_portal_person_gets_the_admission_right_and_no_staff_right() -> None:
    held = portal_auth.rights_of(CUSTOMER)
    assert portal_auth.admission_right(CUSTOMER) in held
    assert not held & {"probe.people.manage", "probe.export"}


def test_each_portal_has_a_cookie_of_its_own() -> None:
    names = {portal_auth.cookie_name(a) for a in portal_auth.PORTAL_AUDIENCES}
    assert len(names) == 3 and "access_token" not in names


def test_a_keys_rights_never_open_a_sensitive_one() -> None:
    tenant = SimpleNamespace(id=uuid4())
    key = SignedInPerson(
        id=uuid4(),
        tenant_id=tenant.id,
        display_name="key",
        email=None,
        audience=STAFF,
        permissions=frozenset({"probe.people.manage"}),
        session_ref="api-key:1",
    )
    assert not authorize_party(
        None, tenant=tenant, party=key, code="probe.people.manage"
    )


def test_a_persons_switch_off_leaves_a_staff_leavers_portal_to_the_access() -> None:
    # A leaver has a staff sign-in: their portal depends on the access alone.
    sql = str(portal_auth._person_works())
    assert "user_credentials" in sql and "parties.is_active" in sql
