"""A customer's device record is retired, and its serial comes back as the same
record. Made-up serials. Not run."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from dotmac_kernel.models import Base, Tenant
from dotmac_pon_access import service
from dotmac_pon_access.models import ALL_MODELS, SCHEMA, Ont
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

NOW = datetime(2030, 1, 1, tzinfo=UTC)


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite:///:memory:", execution_options={"schema_translate_map": {SCHEMA: None}}
    )
    Base.metadata.create_all(
        engine, tables=[Tenant.__table__, *(m.__table__ for m in ALL_MODELS)]
    )
    with Session(engine) as session:
        yield session
    engine.dispose()


def _router(db, tenant, serial="MADE0001"):
    return service.add_customer_device(
        db,
        tenant_id=tenant,
        device_kind="router",
        serial_number=serial,
        vendor_family="maker",
        observed_at=NOW,
    )


def _retire(db, tenant, ont_id):
    service.retire_ont(
        db,
        tenant_id=tenant,
        ont_id=ont_id,
        reason="Broken",
        actor_ref="person-1",
        now=NOW,
    )


def test_a_retired_serial_comes_back_as_the_same_record(db):
    tenant = uuid4()
    first = _router(db, tenant)
    _retire(db, tenant, first)
    assert db.get(Ont, first).retired_on == NOW.date()
    assert _router(db, tenant, "made0001") == first
    assert db.get(Ont, first).retired_on is None
    assert len(db.scalars(select(Ont)).all()) == 1


def test_a_serial_in_use_is_still_refused(db):
    tenant = uuid4()
    _router(db, tenant)
    with pytest.raises(service.PonAccessConflict):
        _router(db, tenant)


def test_retired_once(db):
    tenant = uuid4()
    one = _router(db, tenant)
    _retire(db, tenant, one)
    with pytest.raises(service.PonAccessConflict):
        _retire(db, tenant, one)


@pytest.mark.parametrize(
    ("said", "refusal"),
    [
        ({"state": "assigned"}, service.StillWithCustomer),
        ({"due_back_since": NOW}, service.StillOwed),
    ],
)
def test_not_retired_while_a_customer_has_it_or_owes_it(db, said, refusal):
    tenant = uuid4()
    one = _router(db, tenant)
    for name, value in said.items():
        setattr(db.get(Ont, one), name, value)
    db.flush()
    with pytest.raises(refusal):
        _retire(db, tenant, one)


def test_one_written_off_is_received_back_first(db):
    tenant = uuid4()
    one = _router(db, tenant)
    row = db.get(Ont, one)
    row.state, row.retired_on, row.due_back_from = "retired", NOW.date(), "service-1"
    db.flush()
    with pytest.raises(service.PonAccessConflict):
        _router(db, tenant)
