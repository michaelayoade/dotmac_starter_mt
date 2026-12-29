"""Telling of an alarm and proposing which end feeds, against a database.

Not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import dotmac_operational_escalations.models as escalation_models
import pytest
from dotmac_kernel.models import Base, Tenant
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_network_observability import OpenAlertEvidence, open_alert_evidence, telling
from dotmac_network_observability import models as watching
from dotmac_network_topology import models as topology
from dotmac_network_topology.feeds import propose
from dotmac_network_topology.ports import port_use
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

NOW = datetime(2026, 8, 19, 10, tzinfo=UTC)


@contextmanager
def _db(*schemas: str) -> Iterator[tuple[Session, UUID]]:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {s: None for s in schemas}},
    )
    Base.metadata.create_all(
        engine,
        tables=[Tenant.__table__]
        + [t for t in Base.metadata.sorted_tables if t.schema in schemas],
    )
    with Session(engine) as db:
        tenant = Tenant(slug=f"tenant-{uuid4().hex[:10]}", name="Network tenant")
        db.add(tenant)
        db.flush()
        yield db, tenant.id
    engine.dispose()


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    keys: list[str] = []
    monkeypatch.setattr(
        telling,
        "raise_notice",
        stand_in(telling.raise_notice, lambda *a, key, **k: keys.append(key)),
    )
    monkeypatch.setattr(telling, "raise_for_event", lambda *a, **k: None)
    monkeypatch.setattr(
        telling,
        "_setting",
        lambda db, tenant_id, spec: 60 if spec is telling.settings.TELL_AFTER else "",
    )
    return keys


def test_an_alarm_is_told_once_after_the_wait_and_once_when_over(
    sent: list[str],
) -> None:
    with _db(watching.SCHEMA, escalation_models.SCHEMA) as (db, tenant_id):
        rule = watching.AlarmRule(
            tenant_id=tenant_id,
            name="Not answering",
            metric_code="up",
            compare="below",
            threshold=1,
            for_readings=1,
            severity="major",
            tell=True,
            told_role="admin",
        )
        db.add(rule)
        db.flush()
        opened = open_alert_evidence(
            db,
            tenant_id=tenant_id,
            command=OpenAlertEvidence(
                "router-1", f"rule:{rule.id}", "major", "reading:1", NOW
            ),
        )
        later = NOW + timedelta(seconds=61)
        assert telling.tell(db, tenant_id=tenant_id, now=NOW)["told"] == 0
        assert telling.tell(db, tenant_id=tenant_id, now=later)["told"] == 1
        assert telling.tell(db, tenant_id=tenant_id, now=later)["told"] == 0
        alert = db.get(watching.Alert, opened.id)
        alert.state = "resolved"
        db.flush()
        assert telling.tell(db, tenant_id=tenant_id, now=later)["over"] == 1
        assert telling.tell(db, tenant_id=tenant_id, now=later)["over"] == 0
        assert sent == [f"alarm:{alert.id}", f"alarm:{alert.id}:over"]


def test_a_proposed_feeder_is_recorded_once_and_changes_no_direction() -> None:
    with _db(topology.SCHEMA) as (db, tenant_id):
        said = {"tenant_id": tenant_id, "feeder": "core", "fed": "leaf"}
        assert propose(db, **said, kind="logical", now=NOW)
        assert not propose(db, **said, kind="logical", now=NOW)
        link = db.scalar(select(topology.Link))
        assert link.suggested_feeder == "core"
        assert link.direction == "bidirectional"


def test_a_withdrawn_link_is_not_brought_back() -> None:
    with _db(topology.SCHEMA) as (db, tenant_id):
        said = {"tenant_id": tenant_id, "feeder": "core", "fed": "leaf"}
        assert propose(db, **said, kind="logical", now=NOW)
        db.scalar(select(topology.Link)).state = "withdrawn"
        db.flush()
        assert not propose(db, **said, kind="logical", now=NOW)


def test_a_standing_link_holds_its_port() -> None:
    port = uuid4()
    with _db(topology.SCHEMA) as (db, tenant_id):
        said = {"tenant_id": tenant_id, "feeder": "core", "fed": "leaf"}
        propose(db, **said, kind="physical", now=NOW)
        link = db.scalar(select(topology.Link))
        link.left_port_id = port
        db.flush()
        assert port_use(db, tenant_id, port) == "core to leaf"
        assert port_use(db, tenant_id, uuid4()) == ""
        link.state = "withdrawn"
        db.flush()
        assert port_use(db, tenant_id, port) == ""
