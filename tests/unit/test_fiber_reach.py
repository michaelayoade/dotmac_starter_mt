"""The points a new customer could be joined at."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from dotmac_fiber_plant.manifest import module
from dotmac_fiber_plant.models import SplitterPort, Structure, Termination
from dotmac_fiber_plant.reach import coverage, serving_points
from dotmac_kernel.contributions import ContributionRegistry, install_contributions
from dotmac_kernel.models import Base, Tenant
from dotmac_kernel.places import Place
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

NOW = datetime(2030, 1, 1, tzinfo=UTC)


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_fiber": None}},
    )
    tables = (Structure, SplitterPort, Termination, Place)
    Base.metadata.create_all(
        engine, tables=[Tenant.__table__, *(m.__table__ for m in tables)]
    )
    with Session(engine, expire_on_commit=False) as session:
        yield session


def structure(db, tenant, kind, position):
    row = Structure(
        id=uuid4(),
        tenant_id=tenant,
        code=uuid4().hex,
        name=kind,
        kind=kind,
        location_ref="example",
        position=position,
        created_at=NOW,
    )
    db.add(row)
    db.flush()
    return row.id


def port(db, tenant, structure_id, number):
    row = SplitterPort(
        id=uuid4(),
        tenant_id=tenant,
        structure_id=structure_id,
        role="output",
        number=number,
        label=f"out {number}",
        created_at=NOW,
    )
    db.add(row)
    db.flush()
    return row.id


def test_without_data_nothing_is_known(db):
    assert serving_points(db, uuid4()) == ([], [])


def test_a_splitter_is_open_while_it_has_a_free_output(db):
    tenant = uuid4()
    splitter = structure(db, tenant, "splitter", "1.000000,2.000000")
    port(db, tenant, splitter, 1)
    structure(db, tenant, "cabinet", "3.000000,4.000000")
    known, open_to = serving_points(db, tenant)
    assert len(known) == 2
    assert open_to == [(1.0, 2.0)]


def test_a_cabinet_counts_where_no_port_is_recorded(db):
    tenant = uuid4()
    structure(db, tenant, "cabinet", "3.000000,4.000000")
    assert serving_points(db, tenant) == ([(3.0, 4.0)], [(3.0, 4.0)])


def test_coverage_of_an_unknown_place_is_unknown(db):
    install_contributions(ContributionRegistry([module]))
    tenant = uuid4()
    assert coverage(db, tenant, uuid4())[0] == "unknown"
