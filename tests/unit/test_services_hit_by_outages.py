"""An outage hits the running services behind what it names, once, and ends
once."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import dotmac_customers.models  # noqa: F401  the table a service points to
import pytest
from dotmac_kernel.models import Tenant
from dotmac_services import models, outages
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

TENANT = uuid.uuid4()
OUTAGE = uuid.uuid4()
CUSTOMER = uuid.uuid4()
NOW = datetime(2026, 12, 1, tzinfo=UTC)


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


def _service(db: Session, *, served_from: str, running: bool = True) -> None:
    db.add(
        models.ServiceInstance(
            tenant_id=TENANT,
            customer_reference=f"customer:{uuid.uuid4()}",
            specification_reference="spec",
            customer_id=CUSTOMER,
            served_from_ref=served_from,
            activated_at=NOW if running else None,
        )
    )
    db.flush()


def _hit(db: Session, *refs: str) -> list[uuid.UUID]:
    return outages.record_hit(
        db, TENANT, OUTAGE, refs, summary="Cabinet down", since=NOW
    )


def test_a_customer_is_newly_hit_once(db: Session) -> None:
    _service(db, served_from="cabinet-1")
    _service(db, served_from="cabinet-2")
    _service(db, served_from="cabinet-1", running=False)
    assert _hit(db, "cabinet-1") == [CUSTOMER]
    assert _hit(db, "cabinet-1") == []
    assert _hit(db, "cabinet-1", "cabinet-2") == []
    assert db.query(models.ServiceOutage).count() == 2


def test_it_ends_once(db: Session) -> None:
    _service(db, served_from="cabinet-1")
    _hit(db, "cabinet-1")
    later = NOW + timedelta(hours=1)
    assert outages.end_hit(db, TENANT, OUTAGE, at=later) == [CUSTOMER]
    assert outages.end_hit(db, TENANT, OUTAGE, at=later) == []
