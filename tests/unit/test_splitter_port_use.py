"""A splitter port is free, reserved or used, and only a free one is reserved."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from dotmac_fiber_plant import service
from dotmac_fiber_plant.models import FiberEvent, SplitterPort, Termination
from dotmac_kernel.models import Base, Tenant
from sqlalchemy import create_engine
from sqlalchemy.orm import Session


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_fiber": None}},
    )
    Base.metadata.create_all(
        engine,
        tables=[
            Tenant.__table__,
            SplitterPort.__table__,
            Termination.__table__,
            FiberEvent.__table__,
        ],
    )
    with Session(engine) as session:
        yield session


def test_reserved_released_and_never_reserved_twice(db):
    tenant = uuid4()
    port = SplitterPort(
        tenant_id=tenant,
        structure_id=uuid4(),
        role="output",
        number=1,
        label="1",
        created_at=datetime.now(UTC),
    )
    db.add(port)
    db.flush()
    ask = dict(tenant_id=tenant, port_id=port.id)
    service.set_port_reservation(db, **ask, holder="made-up order")
    assert (port.use, port.reserved_for) == ("reserved", "made-up order")
    with pytest.raises(service.FiberPlantConflict):
        service.set_port_reservation(db, **ask, holder="another")
    service.set_port_reservation(db, **ask, holder=None)
    assert (port.use, port.reserved_for) == ("free", None)
    with pytest.raises(service.FiberPlantConflict):
        service.set_port_reservation(db, **ask, holder=None)
