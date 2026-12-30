"""A cable's strands are added once each, coloured in order, and named so that a
person can pick one. Made-up plant only."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_fiber_plant import definitions, service, settings
from dotmac_fiber_plant.contracts import (
    RegisterCable,
    RegisterStrand,
    RegisterStructure,
    StructureKind,
)
from dotmac_fiber_plant.models import Strand
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.models import Base, Tenant
from dotmac_kernel.settings_models import DomainSetting
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_fiber": None}},
    )
    DomainSetting.__table__.create(engine)  # the company's zone
    Base.metadata.create_all(
        engine,
        tables=[Tenant.__table__]
        + [t for t in Base.metadata.tables.values() if t.schema == "mod_fiber"],
    )
    with Session(engine) as session:
        yield session


def _cable(db, tenant, strands=3):
    ends = [
        service.register_structure(
            db,
            tenant_id=tenant,
            command=RegisterStructure(code, code, StructureKind("cabinet"), "made up"),
        ).id
        for code in ("A", "B")
    ]
    return service.register_cable(
        db,
        tenant_id=tenant,
        command=RegisterCable("C1", "made up", strands, ends[0], ends[1], None),
    ).id


def test_the_missing_strands_are_added_in_colour_order(db, monkeypatch):
    monkeypatch.setattr(
        definitions,
        "resolve_value",
        lambda *a, **k: settings.STRAND_COLOURS.default,
    )
    tenant = uuid4()
    cable = _cable(db, tenant)
    service.register_strand(
        db, tenant_id=tenant, command=RegisterStrand(cable, 2, "green")
    )
    ctx = SimpleNamespace(db=db, tenant_id=tenant)
    definitions._add_strands(ctx, cable, {})
    labels = db.scalars(
        select(Strand.label).where(Strand.tenant_id == tenant).order_by(Strand.ordinal)
    ).all()
    assert labels == ["C1 / 1 blue", "C1 / 2 green", "C1 / 3 green"]
    with pytest.raises(ActionRefused):
        definitions._add_strands(ctx, cable, {})
