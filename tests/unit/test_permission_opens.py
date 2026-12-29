"""A right that also gives another: who may change may open the page."""

from __future__ import annotations

from uuid import uuid4

import pytest
from dotmac_kernel.deps import authorize_party
from dotmac_kernel.models import Tenant
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.permission_provisioning import (
    PermissionPlan,
    RoleDefinition,
    RoleGrant,
    RoleGrantProfile,
)
from dotmac_kernel.permissions import (
    PermissionCatalogue,
    PermissionSpec,
    UndeclaredPermissionError,
    install_permissions,
)
from dotmac_kernel.signed_in import SignedInPerson

from tests.process_catalogues import restored_process_catalogues


def _module(*permissions: PermissionSpec) -> ModuleManifest:
    return ModuleManifest(code="probe", version="1", permissions=permissions)


READ = PermissionSpec("probe.read", default_roles=("viewer",))
CHANGE = PermissionSpec("probe.change", default_roles=("clerk",), opens=("probe.read",))


def test_the_change_right_gives_the_read_right() -> None:
    catalogue = PermissionCatalogue.from_manifests([_module(READ, CHANGE)])
    assert catalogue.require("probe.read").default_roles == ("viewer", "clerk")
    assert catalogue.require("probe.change").default_roles == ("clerk",)


def test_a_profile_that_grants_change_grants_read() -> None:
    plan = PermissionPlan.from_manifests(
        [_module(READ, CHANGE)],
        profiles=[RoleGrantProfile("base", (RoleGrant("clerk", "probe.change"),))],
        roles=[RoleDefinition("clerk", "Clerk")],
    )
    assert RoleGrant("clerk", "probe.read") in plan.grants


def test_opening_an_undeclared_or_sensitive_right_is_refused() -> None:
    with pytest.raises(UndeclaredPermissionError):
        PermissionCatalogue.from_manifests([_module(CHANGE)])
    secret = PermissionSpec("probe.read", sensitive=True)
    with pytest.raises(ValueError, match="may not open"):
        PermissionCatalogue.from_manifests([_module(secret, CHANGE)])


def test_a_person_signed_in_outside_opens_the_page_with_the_change_right() -> None:
    """D-294: the same rule as for a role, and only the page it names."""
    other = PermissionSpec("probe.other")
    catalogue = PermissionCatalogue.from_manifests([_module(READ, CHANGE, other)])
    tenant = Tenant(id=uuid4())
    person = SignedInPerson(
        id=uuid4(),
        tenant_id=tenant.id,
        display_name="Test Person",
        email=None,
        audience="staff",
        permissions=frozenset({"probe.change"}),
    )
    with restored_process_catalogues():
        install_permissions(catalogue)
        ask = {"db": None, "tenant": tenant, "party": person}
        assert authorize_party(code="probe.read", **ask)
        assert not authorize_party(code="probe.other", **ask)


def test_the_jobs_that_hold_a_right_are_named() -> None:
    catalogue = PermissionCatalogue(
        [("stock", PermissionSpec("stock.note.finish", "Finish a note."))],
        job_rights=[
            ("stock.sweep", ("stock.note.finish",)),
            ("stock.other", ()),
        ],
    )

    assert catalogue.jobs_holding("stock.note.finish") == ("stock.sweep",)
    assert catalogue.jobs_holding("stock.note.read") == ()
