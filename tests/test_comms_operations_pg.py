"""K-7 delivery receipts page on real Postgres: RLS isolation and grants.

Drives the REAL composed app (`app.main.app`) through the browser login bridge,
so the facet admission, `require_web_permission` guard, CSRF dependency and the
tenant RLS context are all the production ones. Data is seeded through the
admin session (RLS bypassed) using the kernel's own writers.

Requires real Postgres (`make test-db-up` / `make test-integration`).
"""

from __future__ import annotations

import uuid

from dotmac_kernel import delivery
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from tests.conftest import client_for, provision_owner
from tests.test_admin_portal_e2e import session_without_admission, web_login

ADDRESS = "jane@example.com"


def _seed_bounce(admin_session: Session, tenant, address: str = ADDRESS) -> None:
    delivery.record_receipt(
        admin_session,
        tenant.id,
        channel="email",
        address=address,
        provider="smtp",
        status="bounced",
        provider_message_id=f"m-{uuid.uuid4().hex[:8]}",
        response_code="550",
    )
    admin_session.commit()


def test_a_party_without_the_facet_grant_gets_403(
    app_client: TestClient, admin_session: Session, tenant_a
) -> None:
    provision_owner(
        admin_session, tenant_a, "viewer@tenant-a.example.com", role_slug="viewer"
    )
    _seed_bounce(admin_session, tenant_a)
    a = client_for(app_client, tenant_a.slug)
    # A viewer cannot sign in to the pages (not admitted); with a session of its
    # own the receipts page still refuses.
    session_without_admission(a, "viewer@tenant-a.example.com")

    response = a.get(f"/admin/comms/receipts?address={ADDRESS}", follow_redirects=False)

    assert response.status_code == 403
    assert ADDRESS not in response.text


def test_tenant_b_cannot_see_tenant_a_receipts(
    app_client: TestClient, admin_session: Session, tenant_a, tenant_b
) -> None:
    provision_owner(admin_session, tenant_b, "ops@tenant-b.example.org")
    _seed_bounce(admin_session, tenant_a, "alice@tenant-a-customer.example")
    b = client_for(TestClient(app_client.app), tenant_b.slug)
    web_login(b, "ops@tenant-b.example.org")

    receipts = b.get(
        "/admin/comms/receipts", params={"address": "alice@tenant-a-customer.example"}
    )

    assert receipts.status_code == 200
    assert "bounced" not in receipts.text
    assert "No receipts for this address" in receipts.text
    listing = b.get("/admin/notices/blocked-addresses")
    assert listing.status_code == 200
    assert "alice@tenant-a-customer.example" not in listing.text
