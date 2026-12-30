"""Role/grant (access-admin) and audit isolation canaries."""

from __future__ import annotations

import pytest
from dotmac_kernel.models import Party, PartyType
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from tests.conftest import client_for, provision_and_login
from tests.own_code_stand_in import stand_in

PASSWORD = "correct horse battery staple"


@pytest.fixture(autouse=True)
def _own_code_typed(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests are of tenant isolation, not of the person's own code."""
    stand_in(monkeypatch)


def test_cross_tenant_role_assignment_returns_404(
    app_client: TestClient,
    admin_session: Session,
    tenant_a,
    tenant_b,
):
    a = client_for(app_client, tenant_a.slug)
    a_token = provision_and_login(
        admin_session, tenant_a, a, "admin-a@tenant-a.example.com"
    )
    role_id = _create_role(a, a_token, "support")["id"]

    # A plain (role-less) person party in tenant B — created directly via the
    # admin engine; registration is policy-closed by default (Task 2).
    b_party = Party(
        tenant_id=tenant_b.id,
        party_type=PartyType.person,
        display_name="User B",
        email="user-b@tenant-b.example.org",
    )
    admin_session.add(b_party)
    admin_session.commit()
    b_party_id = str(b_party.id)

    response = a.post(
        "/access-admin/grants",
        headers={"Authorization": f"Bearer {a_token}"},
        json={"party_id": b_party_id, "role_id": role_id},
    )
    assert response.status_code == 404


def test_roles_from_tenant_a_invisible_to_tenant_b(
    app_client: TestClient,
    admin_session: Session,
    tenant_a,
    tenant_b,
):
    a = client_for(app_client, tenant_a.slug)
    a_token = provision_and_login(
        admin_session, tenant_a, a, "roles-a@tenant-a.example.com"
    )
    _create_role(a, a_token, "editor")

    a_roles = a.get(
        "/access-admin/roles", headers={"Authorization": f"Bearer {a_token}"}
    )
    assert a_roles.status_code == 200
    # "admin" was created by `provision_owner` when the tenant's owner was
    # provisioned, "agent" and "supervisor" from the assembly's ticketing role
    # grants; "editor" is the one we made via the API.
    built_in = {"admin", "agent", "supervisor"}
    assert {role["slug"] for role in a_roles.json()} == built_in | {"editor"}

    b = client_for(TestClient(app_client.app), tenant_b.slug)
    b_token = provision_and_login(
        admin_session, tenant_b, b, "roles-b@tenant-b.example.org"
    )
    b_roles = b.get(
        "/access-admin/roles", headers={"Authorization": f"Bearer {b_token}"}
    )
    assert b_roles.status_code == 200
    b_slugs = {role["slug"] for role in b_roles.json()}
    assert b_slugs == built_in
    assert "editor" not in b_slugs


def test_audit_events_from_tenant_a_invisible_to_tenant_b(
    app_client: TestClient,
    admin_session: Session,
    tenant_a,
    tenant_b,
):
    a = client_for(app_client, tenant_a.slug)
    a_token = provision_and_login(
        admin_session, tenant_a, a, "audit-a@tenant-a.example.com"
    )
    role_id = _create_role(a, a_token, "audited-role")["id"]

    a.cookies.set("access_token", a_token)
    seen = a.get("/admin/history")
    assert seen.status_code == 200, seen.text
    assert role_id in seen.text

    b = client_for(TestClient(app_client.app), tenant_b.slug)
    b_token = provision_and_login(
        admin_session, tenant_b, b, "audit-b@tenant-b.example.org"
    )
    b.cookies.set("access_token", b_token)
    other = b.get("/admin/history")
    assert other.status_code == 200, other.text
    assert role_id not in other.text


def _create_role(client: TestClient, token: str, slug: str) -> dict[str, object]:
    response = client.post(
        "/access-admin/roles",
        headers={"Authorization": f"Bearer {token}"},
        json={"slug": slug, "name": slug.replace("-", " ").title()},
    )
    assert response.status_code == 201, response.text
    return response.json()
