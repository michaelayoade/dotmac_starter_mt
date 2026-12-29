"""A login that is made or given a new password is told in the same save; a
password fetch and a save that is undone are not."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from dotmac_kernel.models import Tenant
from dotmac_network_access.logins import bind_login_changed, create_login
from dotmac_network_access.models import AccessLogin
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

TENANT = uuid.uuid4()
TOLD: list[tuple[uuid.UUID, str]] = []


@pytest.fixture
def db() -> Iterator[Session]:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_netaccess": None}},
    )
    Tenant.__table__.create(engine)
    AccessLogin.__table__.create(engine)
    TOLD.clear()
    bind_login_changed(lambda _db, tenant, service: TOLD.append((tenant, service)))
    with Session(engine) as session:
        session.add(Tenant(id=TENANT, slug="a", name="A"))
        session.commit()
        yield session
    bind_login_changed(None)
    engine.dispose()


def _login(db: Session) -> AccessLogin:
    return create_login(
        db,
        tenant_id=TENANT,
        service_ref="service-1",
        username="someone",
        login_id=uuid.uuid4(),
    )


def test_a_new_login_and_a_new_password_are_told_once_each(db: Session) -> None:
    row = _login(db)
    assert TOLD == []
    db.commit()
    assert TOLD == [(TENANT, "service-1")]
    row.login_changed_at = datetime(2030, 1, 1, tzinfo=UTC)
    db.commit()
    assert TOLD == [(TENANT, "service-1")] * 2


def test_a_password_fetch_is_not_a_change(db: Session) -> None:
    row = _login(db)
    db.commit()
    TOLD.clear()
    row.fetched_ref = "request-1"
    db.commit()
    assert TOLD == []


def test_an_undone_save_tells_nothing(db: Session) -> None:
    _login(db)
    db.rollback()
    db.commit()
    assert TOLD == []
