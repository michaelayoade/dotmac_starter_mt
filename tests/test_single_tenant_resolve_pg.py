"""`resolve_single_tenant` against PostgreSQL, as the online application role.

No `create_app`: the calls a worker or script makes. Rows are changed inside a
transaction that is rolled back.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator

import pytest
from dotmac_kernel.tenancy import (
    SingleTenant,
    SingleTenantError,
    bound_single_tenant,
    clear_single_tenant_binding,
    resolve_single_tenant,
)
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session


@pytest.fixture
def db() -> Iterator[Session]:
    url = os.getenv("TEST_MIGRATION_DATABASE_URL")
    if not url:
        pytest.skip("TEST_MIGRATION_DATABASE_URL not set — requires PostgreSQL")
    clear_single_tenant_binding()
    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            transaction = conn.begin()
            try:
                conn.execute(text("DELETE FROM public.tenants"))
                yield Session(bind=conn, join_transaction_mode="create_savepoint")
            finally:
                transaction.rollback()
    finally:
        engine.dispose()
        clear_single_tenant_binding()


def _tenant(db: Session, slug: str, *, active: bool = True) -> uuid.UUID:
    tenant_id = uuid.uuid4()
    db.execute(
        text(
            "INSERT INTO public.tenants (id, slug, name, is_active) "
            "VALUES (:id, :slug, 'Proof', :active)"
        ),
        {"id": tenant_id, "slug": slug, "active": active},
    )
    return tenant_id


def _as_app(db: Session) -> Session:
    db.execute(text("SET LOCAL ROLE app_user"))
    return db


def test_one_tenant_resolves_with_id_and_slug(db: Session) -> None:
    tenant_id = _tenant(db, "proof-one")
    assert resolve_single_tenant(_as_app(db)) == SingleTenant(tenant_id, "proof-one")
    assert bound_single_tenant() == SingleTenant(tenant_id, "proof-one")


def test_no_tenant_is_refused(db: Session) -> None:
    with pytest.raises(SingleTenantError, match="no tenant exists"):
        resolve_single_tenant(_as_app(db))
    assert bound_single_tenant() is None


def test_a_second_tenant_is_refused_even_when_inactive(db: Session) -> None:
    _tenant(db, "proof-one")
    _tenant(db, "proof-two", active=False)
    with pytest.raises(SingleTenantError, match="2 tenants .proof-one, proof-two."):
        resolve_single_tenant(_as_app(db))
    assert bound_single_tenant() is None


def test_an_unreachable_database_is_refused() -> None:
    clear_single_tenant_binding()
    engine = create_engine(
        "postgresql+psycopg://app_user@127.0.0.1:1/none",
        connect_args={"connect_timeout": 2},
    )
    with Session(engine) as session:
        with pytest.raises(SingleTenantError, match="could not be read"):
            resolve_single_tenant(session)
    assert bound_single_tenant() is None
