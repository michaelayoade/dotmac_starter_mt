"""K-7 delivery receipts page (unit). The list of blocked addresses, and lifting
a block, are tested in `test_blocked_addresses.py`.

Route wiring on in-memory SQLite, same app-builder shape as
`tests/unit/test_rbac_web.py` (real auth router for the cookie, real
`require_web_permission` guards, `get_db` overridden). Tenant RLS does not exist
on SQLite: the cross-tenant isolation canary is the Postgres file
`tests/test_comms_operations_pg.py`; here an explicit-`tenant_id` read is still
asserted against a second tenant's rows.
"""

from __future__ import annotations

from collections.abc import Generator

import pytest
from dotmac_kernel import consent, delivery
from dotmac_kernel.deps import get_db
from dotmac_kernel.errors import register_error_handlers
from dotmac_kernel.models import (
    Party,
    PartyPerson,
    PartyRoleGrant,
    PartyType,
    Role,
    Tenant,
    UserCredential,
)
from dotmac_kernel.security import hash_password
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.features.comms_operations import service
from app.features.comms_operations.web import router as comms_web_router
from tests.unit.staff_session_support import sign_in_cookie

PASSWORD = "correct horse battery staple"


def _person(
    db: Session,
    tenant: Tenant,
    email: str,
    *,
    admin: bool,
    role_slug: str = "admin",
) -> Party:
    party = Party(
        tenant_id=tenant.id,
        party_type=PartyType.person,
        display_name=email.split("@")[0],
        email=email,
    )
    db.add(party)
    db.flush()
    db.add(PartyPerson(party_id=party.id, first_name="T", last_name="U"))
    db.add(
        UserCredential(
            tenant_id=tenant.id,
            party_id=party.id,
            password_hash=hash_password(PASSWORD),
        )
    )
    if admin:
        role = Role(tenant_id=tenant.id, slug=role_slug, name=role_slug.title())
        db.add(role)
        db.flush()
        db.add(PartyRoleGrant(tenant_id=tenant.id, party_id=party.id, role_id=role.id))
    db.commit()
    return party


@pytest.fixture()
def admin(db: Session, tenant_row: Tenant) -> Party:
    return _person(db, tenant_row, "admin@example.com", admin=True)


@pytest.fixture()
def plain_user(db: Session, tenant_row: Tenant) -> Party:
    return _person(db, tenant_row, "plain@example.com", admin=False)


@pytest.fixture()
def client(db: Session, tenant_row: Tenant) -> TestClient:
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(comms_web_router)

    @app.middleware("http")
    async def _inject_tenant(request: Request, call_next):
        request.state.tenant = tenant_row
        return await call_next(request)

    def _override_get_db() -> Generator[Session, None, None]:
        yield db

    app.dependency_overrides[get_db] = _override_get_db
    return TestClient(app, raise_server_exceptions=False)


def _login(client: TestClient, db: Session, tenant: Tenant, email: str) -> None:
    sign_in_cookie(client, db, tenant, email, PASSWORD)


def _bounce(db: Session, tenant: Tenant, address: str = "jane@example.com") -> None:
    delivery.record_receipt(
        db,
        tenant.id,
        channel="email",
        address=address,
        provider="smtp",
        status="bounced",
        provider_message_id="m-1",
        response_code="550",
    )
    db.commit()


def test_the_receipts_page_says_what_happened_and_changes_nothing(
    client: TestClient, db: Session, tenant_row: Tenant, admin: Party
) -> None:
    _bounce(db, tenant_row)
    _login(client, db, tenant_row, "admin@example.com")

    page = client.get("/admin/comms/receipts?address=jane@example.com")

    assert page.status_code == 200
    assert "bounced" in page.text and "550" in page.text
    assert "blocks every message" in page.text
    assert "<form hx-post" not in page.text


@pytest.mark.parametrize(
    "path",
    ["/admin/comms/receipts?address=jane@example.com"],
)
def test_permission_denied_without_the_grant(
    client: TestClient, db: Session, tenant_row: Tenant, plain_user: Party, path: str
) -> None:
    _bounce(db, tenant_row)
    _login(client, db, tenant_row, "plain@example.com")

    response = client.get(path, follow_redirects=False)

    assert response.status_code == 403
    assert "550" not in response.text


def test_unauthenticated_requests_are_redirected_to_login(client: TestClient) -> None:
    response = client.get("/admin/comms/receipts", follow_redirects=False)
    assert response.status_code == 302
    assert "/admin/login" in response.headers["location"]


def test_reads_are_scoped_to_the_tenant(db: Session, tenant_row: Tenant) -> None:
    other = Tenant(slug="other-k7", name="Other")
    db.add(other)
    db.commit()
    _bounce(db, other, "theirs@example.com")

    assert (
        service.get_suppression(
            db, other.id, channel="email", address="theirs@example.com"
        )
        is not None
    )
    assert (
        service.get_suppression(
            db, tenant_row.id, channel="email", address="theirs@example.com"
        )
        is None
    )
    assert (
        service.list_receipts(
            db, tenant_row.id, channel="email", address="theirs@example.com"
        )
        == []
    )


def test_kernel_restore_transactional_keeps_the_row_and_refuses_erasure(
    db: Session, tenant_row: Tenant
) -> None:
    from dotmac_kernel.consent import ConsentError, restore_transactional

    consent.suppress(
        db,
        tenant_row.id,
        channel="email",
        address="e@example.com",
        scope="all",
        reason="erasure",
    )
    with pytest.raises(ConsentError):
        restore_transactional(
            db, tenant_row.id, channel="email", address="e@example.com"
        )
    consent.suppress(
        db, tenant_row.id, channel="email", address="m@example.com", scope="marketing"
    )
    with pytest.raises(ConsentError):
        restore_transactional(
            db, tenant_row.id, channel="email", address="m@example.com"
        )
    assert (
        restore_transactional(
            db, tenant_row.id, channel="email", address="none@example.com"
        )
        is None
    )
