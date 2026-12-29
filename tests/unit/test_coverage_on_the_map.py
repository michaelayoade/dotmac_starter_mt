"""A coverage area's border is a map layer; an area switched off is not drawn.
Made-up places. Not run."""

from __future__ import annotations

from uuid import uuid4

from dotmac_kernel.doctype_map import _areas, map_columns
from dotmac_kernel.models import Base, Tenant
from dotmac_qualification import definitions
from dotmac_qualification.models import CoverageArea, NetworkState
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

RING = [[0.0, 0.0], [0.0, 0.01], [0.01, 0.01]]


def test_each_piece_of_an_area_in_use_is_one_ring() -> None:
    assert definitions.AREA  # the record is declared when this is imported
    assert map_columns(CoverageArea) == {"border": "area"}
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={
            "schema_translate_map": {CoverageArea.__table__.schema: None}
        },
    )
    Base.metadata.create_all(engine, tables=[Tenant.__table__, CoverageArea.__table__])
    tenant = uuid4()
    with Session(engine) as db:
        for name, used in (("in use", True), ("ended", False)):
            db.add(
                CoverageArea(
                    tenant_id=tenant,
                    name=name,
                    code=name,
                    border=[RING, RING],
                    serviceable=True,
                    network=next(iter(NetworkState)),
                    is_active=used,
                )
            )
        db.flush()
        out = {"areas": [], "more": False}
        _areas(db, tenant, CoverageArea, "border", "/areas", 10, out)
    assert [area["label"] for area in out["areas"]] == ["in use", "in use"]
    assert out["areas"][0]["ring"] == RING
    engine.dispose()
