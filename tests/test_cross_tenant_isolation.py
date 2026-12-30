"""Cross-tenant isolation canaries.

These tests are the load-bearing invariant for the whole architecture. If they fail,
something is wrong at the routing, application, or RLS layer — and the failure mode
is "data leak between customers", which is unacceptable.

Every new tenant-scoped table MUST add a parallel test in this file (or sibling).

The tests run against a real Postgres because RLS doesn't exist in SQLite. Set
`TEST_DATABASE_URL` to a disposable Postgres before running.

Renamed from the old `/people` API surface to `/parties` (Task 7) — same
isolation semantics, same assertions, new endpoints (`POST /parties/people`,
`GET /parties`, `GET /parties/{id}`, `DELETE /parties/{id}`).

Final-review Group 2: every `/parties` route now carries a per-route
`Depends(require_role("admin"))` guard (mirroring settings/rbac/
custom-fields), so these canaries authenticate as a tenant admin via
`provision_and_login` (`tests/conftest.py`) — registration no longer grants
the admin role (control-plane security Task 2), so each tenant's admin is
provisioned directly and then logged in for a bearer token.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from dotmac_kernel.models import (
    AuthPushAddress,
    AuthSession,
    Party,
    PartyRoleGrantHistory,
    PartyType,
    Role,
    Tenant,
)
from dotmac_kernel.sessions import end_sessions
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, delete, insert, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from tests.conftest import client_for, provision_and_login


def test_person_party_created_in_tenant_a_invisible_to_tenant_b(
    app_client: TestClient,
    admin_session: Session,
    tenant_a,
    tenant_b,
):
    a = client_for(app_client, tenant_a.slug)
    a_token = provision_and_login(
        admin_session, tenant_a, a, "party-admin-a@tenant-a.example.com"
    )
    resp = a.post(
        "/parties/people",
        headers={"Authorization": f"Bearer {a_token}"},
        json={
            "email": "alice@tenant-a.example.com",
            "first_name": "Alice",
            "last_name": "A",
        },
    )
    assert resp.status_code == 201, resp.text
    party_id = resp.json()["id"]

    # From tenant B's subdomain, GET by exact ID must 404.
    b = client_for(TestClient(app_client.app), tenant_b.slug)
    b_token = provision_and_login(
        admin_session, tenant_b, b, "party-admin-b@tenant-b.example.org"
    )
    assert (
        b.get(
            f"/parties/{party_id}", headers={"Authorization": f"Bearer {b_token}"}
        ).status_code
        == 404
    )
    # And listing must not include the party.
    listing = b.get("/parties", headers={"Authorization": f"Bearer {b_token}"}).json()
    assert party_id not in [p["id"] for p in listing]


def test_person_party_delete_from_other_tenant_returns_404(
    app_client: TestClient,
    admin_session: Session,
    tenant_a,
    tenant_b,
):
    a = client_for(app_client, tenant_a.slug)
    a_token = provision_and_login(
        admin_session, tenant_a, a, "party-admin-a@tenant-a.example.com"
    )
    resp = a.post(
        "/parties/people",
        headers={"Authorization": f"Bearer {a_token}"},
        json={
            "email": "bob@tenant-a.example.com",
            "first_name": "Bob",
            "last_name": "B",
        },
    )
    assert resp.status_code == 201
    party_id = resp.json()["id"]

    # Delete from tenant B context — must 404.
    b = client_for(TestClient(app_client.app), tenant_b.slug)
    b_token = provision_and_login(
        admin_session, tenant_b, b, "party-admin-b@tenant-b.example.org"
    )
    assert (
        b.delete(
            f"/parties/{party_id}", headers={"Authorization": f"Bearer {b_token}"}
        ).status_code
        == 404
    )

    # Party still exists in tenant A.
    a2 = client_for(TestClient(app_client.app), tenant_a.slug)
    assert (
        a2.get(
            f"/parties/{party_id}", headers={"Authorization": f"Bearer {a_token}"}
        ).status_code
        == 200
    )


def test_email_can_be_reused_across_tenants(
    app_client: TestClient,
    admin_session: Session,
    tenant_a,
    tenant_b,
):
    """Same email in two tenants is two distinct parties — see ADR D1."""
    a = client_for(app_client, tenant_a.slug)
    a_token = provision_and_login(
        admin_session, tenant_a, a, "party-admin-a@tenant-a.example.com"
    )
    r1 = a.post(
        "/parties/people",
        headers={"Authorization": f"Bearer {a_token}"},
        json={
            "email": "shared@example.com",
            "first_name": "A",
            "last_name": "User",
        },
    )
    assert r1.status_code == 201

    b = client_for(TestClient(app_client.app), tenant_b.slug)
    b_token = provision_and_login(
        admin_session, tenant_b, b, "party-admin-b@tenant-b.example.org"
    )
    r2 = b.post(
        "/parties/people",
        headers={"Authorization": f"Bearer {b_token}"},
        json={
            "email": "shared@example.com",
            "first_name": "B",
            "last_name": "User",
        },
    )
    assert r2.status_code == 201

    # And they have different IDs.
    assert r1.json()["id"] != r2.json()["id"]


def _person_signed_in(db: Session, tenant: Tenant) -> tuple[UUID, UUID]:
    """A person of this company and their sign-in, committed."""
    person = Party(
        tenant_id=tenant.id, party_type=PartyType.person, display_name="Somebody"
    )
    db.add(person)
    db.flush()
    signed_in = AuthSession(
        tenant_id=tenant.id,
        party_id=person.id,
        token_hash=uuid4().hex,
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    )
    db.add(signed_in)
    db.commit()
    return person.id, signed_in.id


@pytest.fixture
def as_everyday_login() -> Iterator[Callable[[UUID], AbstractContextManager[Session]]]:
    """The application's own login, working for one company; one transaction."""
    engine = create_engine(os.environ["DATABASE_URL"], hide_parameters=True)

    @contextmanager
    def working(tenant_id: UUID) -> Iterator[Session]:
        with Session(engine) as db, db.begin():
            db.execute(
                text("SELECT set_config('app.current_tenant', :t, true)"),
                {"t": str(tenant_id)},
            )
            assert db.scalar(text("SELECT current_user")) == "app_user"
            yield db

    yield working
    engine.dispose()


def _address(db: Session, tenant_id: UUID, person: UUID, session_id: UUID) -> None:
    db.execute(
        insert(AuthPushAddress).values(
            id=uuid4(),
            tenant_id=tenant_id,
            party_id=person,
            session_id=session_id,
            address_hash=uuid4().hex,
            address_sealed="sealed",
        )
    )


def test_a_device_hangs_on_a_sign_in_of_its_own_company_only(
    admin_session: Session, tenant_a: Tenant, tenant_b: Tenant, as_everyday_login
) -> None:
    """A key is checked without row security: this one names the company."""
    own, other = tenant_a.id, tenant_b.id
    person, mine = _person_signed_in(admin_session, tenant_a)
    _, others = _person_signed_in(admin_session, tenant_b)

    with as_everyday_login(own) as db:
        _address(db, own, person, mine)
    for tenant_id in (own, other):  # and not by a row of the other company
        with (
            pytest.raises(DBAPIError) as refused,
            as_everyday_login(own) as db,
        ):
            _address(db, tenant_id, person, others)
        said = str(refused.value)
        if tenant_id == own:
            assert "fk_auth_push_addresses_tenant_session" in said
        else:
            assert "row-level security" in said


@pytest.mark.parametrize("ended", ["by its person", "the row taken away"])
def test_an_ended_sign_in_leaves_no_device(
    admin_session: Session, tenant_a: Tenant, as_everyday_login, ended: str
) -> None:
    own = tenant_a.id
    person, mine = _person_signed_in(admin_session, tenant_a)
    _, still = _person_signed_in(admin_session, tenant_a)
    with as_everyday_login(own) as db:
        _address(db, own, person, mine)
        _address(db, own, person, still)
    if ended == "by its person":
        with as_everyday_login(own) as db:
            assert end_sessions(
                db, tenant_id=own, party_id=person, reason="signed out"
            )
    else:  # by the key alone
        admin_session.execute(delete(AuthSession).where(AuthSession.id == mine))
        admin_session.commit()
    with as_everyday_login(own) as db:
        assert list(db.scalars(select(AuthPushAddress.session_id))) == [still]


def test_one_company_cannot_use_up_the_end_of_anothers_grant(
    admin_session: Session, tenant_a: Tenant, tenant_b: Tenant, as_everyday_login
) -> None:
    grant, now = uuid4(), datetime.now(UTC)
    companies = {}
    for tenant in (tenant_a, tenant_b):
        person, _ = _person_signed_in(admin_session, tenant)
        role = Role(tenant_id=tenant.id, slug=f"r{uuid4().hex[:8]}", name="A role")
        admin_session.add(role)
        admin_session.commit()
        companies[tenant.id] = (person, role.id, role.slug)

    def ended(tenant_id: UUID) -> None:
        person, role_id, slug = companies[tenant_id]
        with as_everyday_login(tenant_id) as db:
            db.execute(
                insert(PartyRoleGrantHistory).values(
                    id=uuid4(),
                    tenant_id=tenant_id,
                    grant_id=grant,
                    party_id=person,
                    role_id=role_id,
                    role_slug=slug,
                    role_name="A role",
                    given_at=now,
                    ended_at=now,
                    job="a test",
                )
            )

    for tenant_id in companies:
        ended(tenant_id)
    # within one company a grant still ends once
    with pytest.raises(IntegrityError, match="uq_party_role_grant_history_grant"):
        ended(tenant_a.id)
