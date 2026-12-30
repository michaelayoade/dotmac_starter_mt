"""What devices report as links stands beside the recorded links with the
difference; nothing recorded changes. Made-up devices. Not run."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from dotmac_kernel.models import Base, Tenant
from dotmac_network_topology import reported
from dotmac_network_topology.contracts import LinkState
from dotmac_network_topology.models import Link, ReportedLink
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

NOW = datetime(2030, 1, 1, tzinfo=UTC)


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_nettop": None}},
    )
    Base.metadata.create_all(
        engine,
        tables=[Tenant.__table__, Link.__table__, ReportedLink.__table__],
    )
    with Session(engine) as session:
        yield session
    engine.dispose()


def _link(db, tenant, left, right, port=None):
    row = Link(
        id=uuid4(),
        tenant_id=tenant,
        left_ref=left,
        right_ref=right,
        kind="fibre",
        state="active",
        direction="bidirectional",
        left_port_name=port,
        cost=1,
        source_ref=f"made:{left}:{right}",
        created_at=NOW,
    )
    db.add(row)
    db.flush()
    return row


def _hears(db, tenant, reporter, *seen):
    reported.keep(db, tenant_id=tenant, reporter=reporter, seen=seen, now=NOW)


def _of(db, reporter, other):
    return db.scalar(
        select(ReportedLink.id).where(
            ReportedLink.reporter_ref == reporter, ReportedLink.other_ref == other
        )
    )


def test_each_report_says_what_the_records_hold(db):
    tenant = uuid4()
    _link(db, tenant, "a", "b", port="ether1")
    _link(db, tenant, "a", "c", port="ether2")
    _hears(db, tenant, "a", ("b", "ether1", ""), ("c", "ether9", ""), ("d", "e3", ""))
    ids = [_of(db, "a", other) for other in ("b", "c", "d")]
    said = reported.against_records(db, tenant, ids)
    assert [said[one] for one in ids] == [
        "Recorded",
        "Recorded on another port",
        "Not in the records",
    ]
    assert len(db.scalars(select(Link)).all()) == 2, "a report recorded a link"


def test_each_recorded_link_says_whether_a_device_reports_it(db):
    tenant = uuid4()
    seen = _link(db, tenant, "a", "b")
    missing = _link(db, tenant, "a", "c")
    silent = _link(db, tenant, "x", "y")
    _hears(db, tenant, "a", ("b", "ether1", ""))
    said = reported.reported_of(db, tenant, [seen.id, missing.id, silent.id])
    assert said == {
        seen.id: "Reported by the devices",
        missing.id: "Not in what the devices report",
        silent.id: "No report from either end",
    }
    assert [seen.state, missing.state, silent.state] == ["active"] * 3


def test_a_withdrawn_link_is_no_record(db):
    tenant = uuid4()
    gone = _link(db, tenant, "a", "b")
    gone.state = LinkState.WITHDRAWN.value
    _hears(db, tenant, "a", ("b", "ether1", ""))
    one = _of(db, "a", "b")
    assert reported.against_records(db, tenant, [one]) == {one: "Not in the records"}
    assert gone.state == LinkState.WITHDRAWN.value


def test_a_new_report_replaces_only_that_device_s(db):
    tenant = uuid4()
    _hears(db, tenant, "a", ("b", "ether1", ""))
    _hears(db, tenant, "c", ("d", "ether1", ""))
    _hears(db, tenant, "a", ("e", "ether1", ""))
    held = db.execute(select(ReportedLink.reporter_ref, ReportedLink.other_ref))
    assert sorted(tuple(row) for row in held) == [("a", "e"), ("c", "d")]
