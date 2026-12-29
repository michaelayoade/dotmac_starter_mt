"""From an alarm to one outage: declared once, and alarms behind it make no
second one."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.models import Base, Tenant
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_network_assurance import commands, outages
from dotmac_network_assurance.models import (
    Impact,
    Incident,
    IncidentEvent,
    MaintenanceWindow,
    NotificationEvidence,
)
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

NOW = datetime(2026, 3, 14, 9, 0, tzinfo=UTC)
TENANT = uuid4()
BEHIND = {"router-made-up": ["olt-made-up"]}


@pytest.fixture
def db(monkeypatch):
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_netassure": None}},
    )
    models = (
        Incident,
        IncidentEvent,
        Impact,
        MaintenanceWindow,
        NotificationEvidence,
    )
    Base.metadata.create_all(
        engine, tables=[Tenant.__table__, *(m.__table__ for m in models)]
    )
    monkeypatch.setattr(
        outages,
        "_with_what_is_behind",
        lambda db, t, refs: [*refs, *(b for r in refs for b in BEHIND.get(r, []))],
    )
    with Session(engine, expire_on_commit=False) as session:
        yield session


def declare(db, alert_id, device):
    return outages.declare_from_alarm(
        db,
        tenant_id=TENANT,
        alert_id=alert_id,
        device_ref=device,
        severity="critical",
        summary="Fibre fault at Made-up Hill",
        actor_ref="person-made-up",
        since=NOW,
        now=NOW,
    )


def alarms(monkeypatch, *rows):
    source = type("A", (), {"standing": staticmethod(lambda db, t, now: list(rows))})
    entry = type("E", (), {"target": source})
    monkeypatch.setattr(outages, "active_contributions", lambda point: (entry,))


def propose_on(db, device):
    outages._record(
        db,
        TENANT,
        f"alarm:{uuid4()}",
        (device, f"Alarm on {device}", "critical"),
        NOW,
    )


def test_the_outage_keeps_the_alarm_it_was_declared_from(db):
    alarm = uuid4()
    made = declare(db, alarm, "router-made-up")
    assert made.state == "open"
    assert made.detection_ref == f"alarm:{alarm}"
    assert made.source_observation_refs == [f"alarm:{alarm}"]
    named = db.scalars(select(Impact.subject_ref)).all()
    assert named == ["router-made-up"]
    assert declare(db, alarm, "router-made-up") is None


def test_a_device_behind_an_open_outage_makes_no_second_one(db, monkeypatch):
    declare(db, uuid4(), "router-made-up")
    assert declare(db, uuid4(), "olt-made-up") is None
    alarms(monkeypatch, ("a2", "olt-made-up", "Alarm", "critical"))
    assert outages.propose(db, tenant_id=TENANT, now=NOW) == 0


def test_an_unconfirmed_proposal_hides_and_blocks_nothing(db, monkeypatch):
    propose_on(db, "router-made-up")
    assert outages.covering(db, TENANT, "olt-made-up") is None
    alarms(monkeypatch, ("a2", "olt-made-up", "Alarm", "critical"))
    assert outages.propose(db, tenant_id=TENANT, now=NOW) == 1
    assert declare(db, uuid4(), "olt-made-up") is not None


def test_a_proposal_nobody_confirms_lapses(db, monkeypatch):
    monkeypatch.setattr(outages, "resolve_value", lambda *a, **k: 24)
    propose_on(db, "router-made-up")
    ref = db.scalars(select(Incident.detection_ref)).one()
    standing = (ref.removeprefix("alarm:"), "router-made-up", "Alarm", "critical")
    alarms(monkeypatch, standing)
    outages.propose(db, tenant_id=TENANT, now=NOW + timedelta(hours=25))
    assert db.scalars(select(Incident)).one().resolved_at is not None


def test_the_history_says_who_declared(db):
    declare(db, uuid4(), "router-made-up")
    said = db.execute(select(IncidentEvent.event_type, IncidentEvent.evidence_ref))
    assert ("declared", "person-made-up") in [tuple(row) for row in said]


def test_words_that_name_the_device_are_seen():
    assert outages.names_a_device("Alarm on ROUTER-made-up", ["router-made-up"])
    assert not outages.names_a_device("Fault at Made-up Hill", ["router-made-up"])
    assert outages.names_a_device("Core One is down", ["core one"])
    assert outages.names_a_device("Fault at 192.0.2.7", [])
    assert outages.names_a_device("Fault at 2001:db8::1", [])
    for said in (
        "Fault at 192.0.2.7.",
        "Fault (192.0.2.7)",
        "Fault at fe80::1.",
        "Fault on 00-00-5e-00-53-01",
    ):
        assert outages.names_a_device(said, []), said
    assert not outages.names_a_device("Down since 10.30 on 27.12.", [])


def test_a_proposal_is_confirmed_not_doubled(db):
    alarm = uuid4()
    outages._record(
        db,
        TENANT,
        f"alarm:{alarm}",
        ("router-made-up", "Alarm on router-made-up", "critical"),
        NOW,
    )
    made = declare(db, alarm, "router-made-up")
    assert made.state == "open"
    assert len(db.scalars(select(Incident)).all()) == 1


def test_who_heard_of_it_hears_it_is_solved_whatever_the_words_name(monkeypatch):
    customer, sent = uuid4(), []
    partner = SimpleNamespace(over=lambda *a, **k: [customer], people=None)
    monkeypatch.setattr(outages, "_partners", lambda: (partner,))
    monkeypatch.setattr(outages, "device_names", lambda *a: ["router-made-up"])
    monkeypatch.setattr(
        outages,
        "tell",
        stand_in(outages.tell, lambda *a, **k: sent.append(k) or [customer]),
    )
    monkeypatch.setattr(outages, "_heard_later", lambda *a: set())
    solved = SimpleNamespace(
        id=uuid4(),
        tenant_id=uuid4(),
        state="resolved",
        resolved_at=datetime.now(UTC),
        summary="router-made-up is down",
        resolution_code="solved",
        told_at=None,
    )
    outages.name_hit(None, tenant_id=solved.tenant_id, incident=solved)
    assert [k["words"] for k in sent] == [outages.UNNAMED_SOLVED]


def test_planned_work_names_no_device(monkeypatch):
    monkeypatch.setattr(commands, "device_names", lambda *a: ["router-made-up"])
    for words in ("Work on ROUTER-made-up", "Work on 192.0.2.7."):
        with pytest.raises(commands.Unnamed):
            commands.plan_maintenance(
                None,
                tenant_id=uuid4(),
                record_id=uuid4(),
                summary=words,
                starts_at=datetime.now(UTC),
                ends_at=datetime.now(UTC),
                affected="",
            )


def one_feed(monkeypatch, feeds):
    """What the known links say feeds each device, where they are sure."""
    monkeypatch.setattr(
        outages,
        "_link_partners",
        lambda name: (
            [lambda db, t, ref: feeds.get(ref, "")] if name == "fed_only_by" else []
        ),
    )


@pytest.mark.parametrize("first", ["router-made-up", "olt-made-up"])
def test_a_router_and_the_olt_surely_behind_it_are_one_proposal(db, monkeypatch, first):
    one_feed(monkeypatch, {"olt-made-up": "router-made-up"})
    second = {"router-made-up": "olt-made-up", "olt-made-up": "router-made-up"}[first]
    alarms(monkeypatch, ("a1", first, "Alarm", "critical"))
    assert outages.propose(db, tenant_id=TENANT, now=NOW) == 1
    alarms(
        monkeypatch,
        ("a1", first, "Alarm", "critical"),
        ("a2", second, "Alarm", "critical"),
    )
    assert outages.propose(db, tenant_id=TENANT, now=NOW) == 0
    one = db.scalars(select(Incident)).one()
    assert set(db.scalars(select(Impact.subject_ref))) == {first, second}
    assert one.source_observation_refs == ["alarm:a1", "alarm:a2"]
    # the first alarm ends and the second stands: the proposal stays
    alarms(monkeypatch, ("a2", second, "Alarm", "critical"))
    assert outages.propose(db, tenant_id=TENANT, now=NOW) == 0
    assert db.scalars(select(Incident)).one().resolved_at is None


def test_the_joined_alarm_declares_the_same_outage(db, monkeypatch):
    one_feed(monkeypatch, {"olt-made-up": "router-made-up"})
    router, olt = uuid4(), uuid4()
    alarms(
        monkeypatch,
        (str(router), "router-made-up", "Alarm", "critical"),
        (str(olt), "olt-made-up", "Alarm", "critical"),
    )
    assert outages.propose(db, tenant_id=TENANT, now=NOW) == 1
    assert declare(db, olt, "olt-made-up").state == "open"
    assert len(db.scalars(select(Incident)).all()) == 1


def test_an_outage_joined_into_another_tells_nothing_and_is_over(db, monkeypatch):
    first = declare(db, uuid4(), "olt-made-up")
    second = declare(db, uuid4(), "router-made-up")
    sent = []
    monkeypatch.setattr(
        outages, "tell", stand_in(outages.tell, lambda *a, **k: sent.append(k) or set())
    )
    commands.join_into(
        db,
        tenant_id=TENANT,
        incident_id=first.id,
        target_id=second.id,
        actor_ref="person-made-up",
        now=NOW,
    )
    assert (first.resolution_code, second.resolved_at) == ("joined", None)
    named = db.scalars(
        select(Impact.subject_ref).where(Impact.incident_id == second.id)
    )
    assert set(named) == {"router-made-up", "olt-made-up"}
    assert sent == []


def test_a_customer_a_linked_outage_still_hits_is_not_told_solved(db, monkeypatch):
    one_feed(monkeypatch, {"olt-made-up": "router-made-up"})
    first = declare(db, uuid4(), "olt-made-up")
    second = declare(db, uuid4(), "router-made-up")
    # the second says nothing to this customer: the first one told them
    customer = uuid4()
    outages.note_hit(db, TENANT, second, [customer], NOW)
    first.resolved_at = NOW
    db.flush()
    assert customer in outages._heard_later(db, TENANT, first)
