"""A signed-in session for tests that are not about signing in."""

from __future__ import annotations

from dotmac_kernel.models import Tenant
from dotmac_staff_workspace.signin import service
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session


def session_token(db: Session, tenant: Tenant, email: str, password: str) -> str:
    """Issue a real session through the sign-in owner and commit it."""
    if not db.in_transaction():
        db.begin()
    token = service.api_sign_in(db, tenant, email, password)
    db.commit()
    return token


def sign_in_cookie(
    client: TestClient, db: Session, tenant: Tenant, email: str, password: str
) -> str:
    token = session_token(db, tenant, email, password)
    client.cookies.set("access_token", token)
    return token
