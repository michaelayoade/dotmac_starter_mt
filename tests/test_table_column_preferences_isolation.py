"""Postgres canary for the staff table preference tenant boundary."""

from __future__ import annotations

import os
import uuid
from collections.abc import Generator

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker


@pytest.fixture(scope="module")
def tenant_engine() -> Generator[Engine, None, None]:
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL not set — requires migrated PostgreSQL")
    engine = create_engine(url, future=True)
    yield engine
    engine.dispose()


@pytest.fixture()
def tenant_sessions(tenant_engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=tenant_engine, autoflush=False)


def _as_tenant(factory: sessionmaker[Session], tenant_id: uuid.UUID) -> Session:
    session = factory()
    session.execute(
        text("SELECT set_config('app.current_tenant', :tenant_id, true)"),
        {"tenant_id": str(tenant_id)},
    )
    return session


def test_preference_cannot_cross_tenants(
    admin_session: Session,
    tenant_a,
    tenant_b,
    tenant_sessions: sessionmaker[Session],
) -> None:
    party_id = uuid.uuid4()
    table_key = f"canary-{uuid.uuid4().hex[:12]}"
    admin_session.execute(
        text(
            "INSERT INTO parties (id, tenant_id, party_type, display_name) "
            "VALUES (:id, :tenant_id, 'person', 'Table canary')"
        ),
        {"id": str(party_id), "tenant_id": str(tenant_a.id)},
    )
    admin_session.commit()

    a = _as_tenant(tenant_sessions, tenant_a.id)
    try:
        a.execute(
            text(
                "INSERT INTO table_column_preferences "
                "(id, tenant_id, party_id, table_key, visible_columns) "
                "VALUES (:id, :tenant_id, :party_id, :table_key, "
                "CAST(:visible_columns AS jsonb))"
            ),
            {
                "id": str(uuid.uuid4()),
                "tenant_id": str(tenant_a.id),
                "party_id": str(party_id),
                "table_key": table_key,
                "visible_columns": '["name"]',
            },
        )
        a.commit()
    finally:
        a.close()

    b = _as_tenant(tenant_sessions, tenant_b.id)
    try:
        assert (
            b.execute(
                text("SELECT id FROM table_column_preferences WHERE table_key = :key"),
                {"key": table_key},
            ).fetchall()
            == []
        )
        with pytest.raises(DBAPIError):
            b.execute(
                text(
                    "INSERT INTO table_column_preferences "
                    "(id, tenant_id, party_id, table_key, visible_columns) "
                    "VALUES (:id, :tenant_id, :party_id, :key, "
                    "CAST(:visible_columns AS jsonb))"
                ),
                {
                    "id": str(uuid.uuid4()),
                    "tenant_id": str(tenant_a.id),
                    "party_id": str(party_id),
                    "key": table_key + "-forged",
                    "visible_columns": '["name"]',
                },
            )
    finally:
        b.rollback()
        b.close()

    admin_session.execute(
        text("DELETE FROM parties WHERE id = :party_id"),
        {"party_id": str(party_id)},
    )
    admin_session.commit()
