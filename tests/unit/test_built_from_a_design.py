"""A splitter port keeps its history, and an issued design's route is accepted
as built as one cable. Made-up plant only. Not run."""

from __future__ import annotations

from datetime import UTC, date, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_fiber_plant import definitions, ends, plant_changes, service
from dotmac_fiber_plant.contracts import RegisterStructure, StructureKind
from dotmac_fiber_plant.models import Cable, Change, Design, SplitterPort
from sqlalchemy import select

from tests.unit.test_fiber_strands import db

__all__ = ["db"]

NOW = datetime(2030, 1, 1, tzinfo=UTC)
ROUTE = "0.001000,0.001000;0.002000,0.002000"


def _point(db, tenant, code, kind="cabinet"):
    return service.register_structure(
        db,
        tenant_id=tenant,
        command=RegisterStructure(code, code, StructureKind(kind), "made up"),
    ).id


def test_a_port_s_page_shows_what_happened_to_it(db):
    tenant = uuid4()
    port = service.add_splitter_port(
        db,
        tenant_id=tenant,
        structure_id=_point(db, tenant, "S1", "splitter"),
        role="output",
        number=1,
        label="one",
    )
    service.set_port_reservation(db, tenant_id=tenant, port_id=port, holder="made-up")
    service.set_port_reservation(db, tenant_id=tenant, port_id=port, holder=None)
    today = date.today()
    ends.retire_record(db, tenant, SplitterPort, port, today, today)
    said = definitions._port_history(
        db, SimpleNamespace(tenant_id=tenant), [port], None
    )[port]
    for word in ("Fitted", "Reserved for made-up", "Released", "Retired"):
        assert word in said


def _design(db, tenant, state="issued"):
    row = Design(
        id=uuid4(),
        tenant_id=tenant,
        code="D-1",
        version=1,
        title="made up",
        for_ref="",
        route_path=ROUTE,
        state=state,
        drawn_by_ref="person-1",
    )
    db.add(row)
    db.flush()
    return row


def _accept(db, tenant, design, start, end, code="C-9"):
    return plant_changes.ask_as_built(
        db,
        tenant_id=tenant,
        change_id=uuid4(),
        design_id=design.id,
        new={
            "code": code,
            "name": "made up",
            "strands": "4",
            "start": str(start),
            "end": str(end),
        },
        why="",
        actor_ref="person-1",
        actor=None,
        now=NOW,
    )


def test_an_issued_design_is_accepted_as_one_cable(db, monkeypatch):
    monkeypatch.setattr(plant_changes, "approval_on", lambda *a: False)
    tenant = uuid4()
    start, end = _point(db, tenant, "A"), _point(db, tenant, "B")
    change = _accept(db, tenant, _design(db, tenant), start, end)
    cable = db.scalars(select(Cable)).one()
    assert (cable.id, cable.code, cable.route_path) == (change.asset_id, "C-9", ROUTE)
    assert change.design_id is not None


def test_while_approval_is_on_no_cable_is_made_without_it(db, monkeypatch):
    monkeypatch.setattr(plant_changes, "approval_on", lambda *a: True)
    tenant = uuid4()
    start, end = _point(db, tenant, "A"), _point(db, tenant, "B")
    with pytest.raises(plant_changes.PlantChangeError):
        _accept(db, tenant, _design(db, tenant), start, end)
    assert db.scalars(select(Cable)).all() == []


def test_only_an_issued_design_is_built_to(db):
    tenant = uuid4()
    start, end = _point(db, tenant, "A"), _point(db, tenant, "B")
    with pytest.raises(plant_changes.PlantChangeError):
        _accept(db, tenant, _design(db, tenant, "draft"), start, end)
    assert db.scalars(select(Change)).all() == []
