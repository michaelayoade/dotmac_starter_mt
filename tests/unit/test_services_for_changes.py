"""What services answers about a change: whose service, what it waits for, and
a move that waits for its visit."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import dotmac_customers.models  # noqa: F401  the table a service points to
import pytest
from dotmac_kernel.models import Tenant
from dotmac_services import models
from dotmac_services.changes import ForChanges
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

TENANT = uuid.uuid4()
CUSTOMER = uuid.uuid4()
AGREED = datetime(2026, 12, 1, tzinfo=UTC)

OLD, NEW = uuid.uuid4(), uuid.uuid4()


@pytest.fixture
def db() -> Iterator[Session]:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={
            "schema_translate_map": {"mod_services": None, "mod_customers": None}
        },
    )
    Tenant.__table__.create(engine)
    for name in models.TENANT_TABLES:
        models.metadata_table(name).create(engine)
    with Session(engine) as session:
        session.add(Tenant(id=TENANT, slug="a", name="A"))
        session.flush()
        yield session
    engine.dispose()


def _service(db: Session, label: str) -> models.ServiceInstance:
    row = models.ServiceInstance(
        tenant_id=TENANT,
        customer_reference=f"customer:{uuid.uuid4()}",
        specification_reference="spec",
        customer_id=CUSTOMER,
        label=label,
        address_id=OLD,
    )
    db.add(row)
    db.flush()
    return row


def _asked(db: Session, said: str) -> tuple[uuid.UUID, str] | None:
    return ForChanges().service_of(db, TENANT, CUSTOMER, said)


def test_the_only_service_needs_no_name_two_need_one(db: Session) -> None:
    home = _service(db, "Home")
    assert _asked(db, "") == (home.id, "Home")
    _service(db, "Office")
    assert _asked(db, "") is None
    assert _asked(db, "home") == (home.id, "Home")
    assert _asked(db, "elsewhere") is None
    assert ForChanges().service_of(db, TENANT, uuid.uuid4(), "Home") is None


def test_a_move_waits_for_a_visit_after_it_was_agreed(db: Session) -> None:
    home = _service(db, "Home")
    home.last_installed_at = AGREED - timedelta(days=30)

    def move() -> str:
        return ForChanges().move(
            db,
            TENANT,
            home.id,
            address=str(NEW),
            confirmed_at=AGREED,
            actor_ref="job:changes",
            now=AGREED,
        )

    assert move()
    assert home.address_id == OLD
    home.last_installed_at = AGREED + timedelta(days=2)
    assert move() == ""
    assert home.address_id == NEW
    assert move() == ""
