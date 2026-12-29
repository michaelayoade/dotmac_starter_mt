"""Device changes: the safety points, with made-up recorded device answers.

Written from the definitions, not carried over from any product.
"""

from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from dotmac_kernel.contributions import ContributionRegistry, install_contributions
from dotmac_kernel.models import Base, Tenant
from dotmac_network_control import desired, sending, settings
from dotmac_network_control.manifest import module as network_module
from dotmac_network_control.models import (
    DEVICE_MODELS,
    ChangeStatus,
    DeviceChange,
    DeviceRollout,
    DeviceSection,
    RolloutStatus,
    SendPolicy,
)
from dotmac_network_control.sections import SectionError, compose_configuration
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

NOW = datetime(2030, 1, 1, tzinfo=UTC)
ROW = "router_row:ppp_profile:basic"

# made-up recorded answers
ROUTER_OLD = {
    "rows": [{"key": "basic", "ours": True, "fields": {".id": "*1", "rate": "1M"}}]
}
ROUTER_NEW = {
    "rows": [{"key": "basic", "ours": True, "fields": {".id": "*1", "rate": "2M"}}]
}
ACS_ANSWER = {
    "values": {"Example.SSID": {"value": "old-name", "type": "xsd:string"}},
    "missing": [],
    "hidden": [],
    "read_from": "device",
}


@pytest.fixture(autouse=True)
def nobody_holds_back():
    install_contributions(ContributionRegistry([network_module]))


class Carrier:
    def __init__(self, answer=ROUTER_OLD):
        self.answer, self.ended, self.sent = answer, "done", []

    def read(self, open_session, tenant_id, connection, capability_id, payload):
        if self.answer is None:
            raise LookupError("no_answer")
        return self.answer

    def send(
        self,
        db,
        tenant_id,
        connection,
        capability_id,
        operation,
        body,
        key,
        secrets=None,
    ):
        self.sent.append((connection, operation, dict(body), key))
        return str(uuid4())

    def withdraw(self, db, tenant_id, operation_ref):
        self.ended = "not_sent"

    def outcome(self, db, tenant_id, operation_ref):
        return self.ended

    def why(self, db, tenant_id, operation_ref):
        return "another_login" if self.ended == "refused" else ""


@pytest.fixture
def held(monkeypatch):
    from cryptography.fernet import Fernet

    monkeypatch.setenv("SETTINGS_ENCRYPTION_KEY", Fernet.generate_key().decode())
    said = {spec.key: spec.default for spec in settings.SPECS}
    monkeypatch.setattr(desired, "_setting", lambda db, tenant, spec: said[spec.key])
    return said


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_netctrl": None}},
    )
    Base.metadata.create_all(
        engine,
        tables=[
            Tenant.__table__,
            *(m.__table__ for m in (*DEVICE_MODELS, SendPolicy)),
        ],
    )
    with Session(engine, expire_on_commit=False) as session:
        yield session


def opener(db):
    @contextmanager
    def open_session():
        yield db
        db.commit()

    return open_session


def sends(db, tenant, connection):
    """A person turned sending on for the connection."""
    sending.policy_made(db, tenant, connection).mode = "all"
    db.flush()


def router(db, tenant, address="192.0.2.10", ref="device-1"):
    sends(db, tenant, "edge routers")
    access = desired.attach(
        db,
        tenant_id=tenant,
        device_ref=ref,
        device_type="routeros",
        connection="edge routers",
        address=address,
    )
    return desired.set_wanted(
        db,
        tenant_id=tenant,
        access_id=access,
        section=ROW,
        wanted={"values": {"rate": "2M"}},
        writer="network_control",
        actor_ref="person-1",
        now=NOW,
    )


def planned(db, tenant, section, carrier):
    assert desired.look(opener(db), carrier, tenant, section, NOW)
    return desired.plan_change(
        db, tenant_id=tenant, section_id=section, requested_by="person-1", now=NOW
    )


def approve(db, change_id):
    desired.move_change(db.get(DeviceChange, change_id), ChangeStatus.APPROVED)


def test_no_change_is_planned_without_a_look(db, held):
    tenant = uuid4()
    section = router(db, tenant)
    with pytest.raises(desired.DeviceError, match="look at the device"):
        desired.plan_change(
            db, tenant_id=tenant, section_id=section, requested_by="p", now=NOW
        )


def test_an_old_look_does_not_count(db, held):
    tenant = uuid4()
    section = router(db, tenant)
    desired.look(opener(db), Carrier(), tenant, section, NOW)
    with pytest.raises(desired.DeviceError, match="look at the device"):
        desired.plan_change(
            db,
            tenant_id=tenant,
            section_id=section,
            requested_by="p",
            now=NOW + timedelta(hours=1),
        )


def test_a_change_waits_for_approval_and_keeps_what_was_there(db, held):
    tenant, carrier = uuid4(), Carrier()
    change = planned(db, tenant, router(db, tenant), carrier)
    row = db.get(DeviceChange, change)
    assert row.state is ChangeStatus.APPROVAL
    assert desired.before_of(row)["values"] == {"rate": "1M"}
    assert "1M" not in row.before_secret_sealed.stored
    assert not desired.send(db, carrier, tenant_id=tenant, change_id=change)
    assert carrier.sent == []


def test_an_approved_change_is_handed_over_once(db, held):
    tenant, carrier = uuid4(), Carrier()
    change = planned(db, tenant, router(db, tenant), carrier)
    approve(db, change)
    assert desired.send(db, carrier, tenant_id=tenant, change_id=change)
    assert not desired.send(db, carrier, tenant_id=tenant, change_id=change)
    assert len(carrier.sent) == 1
    body = carrier.sent[0][2]
    assert body["device_address"] == "192.0.2.10"
    assert body["expect"] == {"rate": "1M"}


def test_an_uncertain_change_is_looked_up_and_never_sent_again(db, held):
    tenant, carrier = uuid4(), Carrier()
    change = planned(db, tenant, router(db, tenant), carrier)
    approve(db, change)
    desired.send(db, carrier, tenant_id=tenant, change_id=change)
    carrier.ended = "unknown"
    for _ in range(2):
        desired.run_devices(opener(db), carrier, tenant, NOW)
    assert db.get(DeviceChange, change).state is ChangeStatus.UNKNOWN
    assert len(carrier.sent) == 1
    carrier.answer = ROUTER_NEW
    desired.run_devices(opener(db), carrier, tenant, NOW)
    assert db.get(DeviceChange, change).state is ChangeStatus.DONE


def test_done_is_only_what_the_device_reads_back(db, held):
    tenant, carrier = uuid4(), Carrier()
    change = planned(db, tenant, router(db, tenant), carrier)
    approve(db, change)
    desired.send(db, carrier, tenant_id=tenant, change_id=change)
    # the engine says done, the device still holds the old value
    assert (
        desired.follow(opener(db), carrier, tenant, change, NOW) is ChangeStatus.UNKNOWN
    )


def test_a_device_takes_one_change_at_a_time(db, held):
    tenant, carrier = uuid4(), Carrier()
    section = router(db, tenant)
    planned(db, tenant, section, carrier)
    with pytest.raises(desired.DeviceError, match="not finished"):
        desired.plan_change(
            db, tenant_id=tenant, section_id=section, requested_by="p", now=NOW
        )


def test_a_new_wish_withdraws_what_was_not_sent(db, held):
    tenant, carrier = uuid4(), Carrier()
    section = router(db, tenant)
    change = planned(db, tenant, section, carrier)
    approve(db, change)
    desired.set_wanted(
        db,
        tenant_id=tenant,
        access_id=db.get(DeviceSection, section).access_id,
        section=ROW,
        wanted={"values": {"rate": "3M"}},
        writer="network_control",
        actor_ref="person-1",
        now=NOW,
    )
    assert db.get(DeviceChange, change).state is ChangeStatus.CANCELLED


def test_a_part_has_one_writer_and_no_password(db, held):
    tenant = uuid4()
    access = db.get(DeviceSection, router(db, tenant)).access_id
    for writer, wanted, error in (
        ("pon_access", {"values": {"rate": "2M"}}, desired.DeviceError),
        ("network_control", {"values": {"password": "made-up"}}, SectionError),
    ):
        with pytest.raises(error):
            desired.set_wanted(
                db,
                tenant_id=tenant,
                access_id=access,
                section=ROW,
                wanted=wanted,
                writer=writer,
                actor_ref="p",
                now=NOW,
            )


def test_nothing_is_planned_by_itself_unless_set(db, held):
    tenant, carrier = uuid4(), Carrier()
    router(db, tenant)
    assert desired.run_devices(opener(db), carrier, tenant, NOW)["planned"] == 0
    assert carrier.sent == []


def test_a_group_changes_one_device_first_and_stops_at_a_failure(db, held):
    tenant, carrier = uuid4(), Carrier()
    for number in (10, 11, 12):
        section = router(db, tenant, f"192.0.2.{number}", f"device-{number}")
        desired.look(opener(db), carrier, tenant, section, NOW)
    group = desired.start_rollout(
        db, tenant_id=tenant, name="rates", section=ROW, requested_by="p", now=NOW
    )
    for row in db.scalars(select(DeviceChange)):
        approve(db, row.id)
    desired.run_devices(opener(db), carrier, tenant, NOW)
    assert len(carrier.sent) == 1
    carrier.ended = "refused"
    desired.run_devices(opener(db), carrier, tenant, NOW)
    assert len(carrier.sent) == 1
    assert db.get(DeviceRollout, group).state is RolloutStatus.STOPPED


def test_a_service_vlan_is_never_left_out():
    # D-179
    pack = {"Example.SSID": {"value": "a", "type": "xsd:string"}}
    with pytest.raises(SectionError, match="VLAN"):
        compose_configuration(
            service={}, profile={}, pack=pack, vlan=100, vlan_paths=""
        )
    held = compose_configuration(
        service={}, profile={}, pack=pack, vlan=100, vlan_paths="Example.VLAN"
    )
    assert held["parameters"]["Example.VLAN"]["value"] == 100


def test_access_from_outside_needs_its_setting_and_no_second_approval(db, held):
    tenant, carrier = uuid4(), Carrier(ACS_ANSWER)
    sends(db, tenant, "acs")
    desired.attach(
        db,
        tenant_id=tenant,
        device_ref="customer-1",
        device_type="acs",
        connection="acs",
        remote_ref="made-up-id",
    )
    ask = dict(
        tenant_id=tenant,
        device_ref="customer-1",
        actor_ref="p",
        now=NOW,
        opened=True,
    )
    with pytest.raises(SectionError, match="not set up"):
        desired.carry_remote_access(db, **ask)
    held["remote_access_parameters"] = (
        '{"Example.SSID": {"open": "new-name", "closed": "old-name",'
        ' "type": "xsd:string"}}'
    )
    desired.carry_remote_access(db, **ask)
    part = db.scalar(select(DeviceSection).where(DeviceSection.tenant_id == tenant))
    # what shuts it is kept, and used even once the setting is gone
    assert "old-name" in part.shut
    desired.run_devices(opener(db), carrier, tenant, NOW)
    assert carrier.sent[0][1] == "parameters.set"
    assert carrier.sent[0][2]["device"] == "made-up-id"


def _outside(db, held):
    tenant = uuid4()
    sends(db, tenant, "acs")
    desired.attach(
        db,
        tenant_id=tenant,
        device_ref="customer-1",
        device_type="acs",
        connection="acs",
        remote_ref="made-up-id",
    )
    ask = dict(tenant_id=tenant, device_ref="customer-1", actor_ref="p", now=NOW)
    return tenant, ask


def _paths(*names):
    return json.dumps(
        {
            n: {"open": "new-name", "closed": "old-name", "type": "xsd:string"}
            for n in names
        }
    )


def test_a_mistyped_path_corrected_later_does_not_keep_the_device_open(db, held):
    tenant, ask = _outside(db, held)
    held["remote_access_parameters"] = _paths("Example.SSID", "Example.Mistyped")
    desired.carry_remote_access(db, opened=True, **ask)
    part = db.scalar(select(DeviceSection).where(DeviceSection.tenant_id == tenant))
    # the device answers: one path it doesn't have
    desired.record_seen(
        db, tenant_id=tenant, section_id=part.id, answer=ACS_ANSWER, now=NOW
    )
    held["remote_access_parameters"] = _paths("Example.SSID")
    desired.carry_remote_access(db, opened=True, **ask)
    assert "Mistyped" not in part.shut
    desired.carry_remote_access(db, opened=False, **ask)
    assert "Mistyped" not in part.wanted


def test_a_path_that_went_missing_never_stops_the_others_being_shut(db, held):
    tenant, ask = _outside(db, held)
    held["remote_access_parameters"] = _paths("Example.SSID", "Example.Gone")
    desired.carry_remote_access(db, opened=True, **ask)
    desired.carry_remote_access(db, opened=False, **ask)
    part = db.scalar(select(DeviceSection).where(DeviceSection.tenant_id == tenant))
    still_open = dict(
        ACS_ANSWER,
        values={"Example.SSID": {"value": "new-name", "type": "xsd:string"}},
    )
    differ = desired.record_seen(
        db, tenant_id=tenant, section_id=part.id, answer=still_open, now=NOW
    )
    assert differ == ["Example.SSID"]
    assert "Example.Gone" in part.look_failed


def test_an_answer_with_none_of_the_paths_is_never_shut(db, held):
    tenant, ask = _outside(db, held)
    held["remote_access_parameters"] = _paths("Example.Gone")
    desired.carry_remote_access(db, opened=True, **ask)
    desired.carry_remote_access(db, opened=False, **ask)
    part = db.scalar(select(DeviceSection).where(DeviceSection.tenant_id == tenant))
    assert desired.record_seen(
        db, tenant_id=tenant, section_id=part.id, answer=ACS_ANSWER, now=NOW
    ) == ["Example.Gone"]


@pytest.mark.parametrize(
    ("device_until", "sent"),
    [("2030-01-02T14:00:00Z", 1), ("2000-01-01T00:00:00Z", 0)],
)
def test_with_control_off_a_shortened_end_is_sent(db, held, device_until, sent):
    tenant, ask = _outside(db, held)
    held["remote_access_parameters"] = json.dumps(
        {
            "Example.SSID": {
                "open": "new-name",
                "closed": "old-name",
                "type": "xsd:string",
            },
            "Example.Until": {"until": True, "type": "xsd:dateTime"},
        }
    )
    # open with the later end, or never opened: only the first is shortened
    values = {
        "Example.SSID": {
            "value": "new-name" if sent else "old-name",
            "type": "xsd:string",
        },
        "Example.Until": {"value": device_until, "type": "xsd:dateTime"},
    }
    carrier = Carrier(dict(ACS_ANSWER, values=values))
    until = datetime(2030, 1, 2, 12, tzinfo=UTC)
    desired.carry_remote_access(db, opened=True, until=until, **ask)
    desired.run_devices(opener(db), carrier, tenant, NOW, closing_only=True)
    assert len(carrier.sent) == sent


def test_with_control_off_only_shutting_is_sent(db, held):
    tenant, ask = _outside(db, held)
    carrier = Carrier(ACS_ANSWER)
    held["remote_access_parameters"] = _paths("Example.SSID")
    desired.carry_remote_access(db, opened=True, **ask)
    desired.run_devices(opener(db), carrier, tenant, NOW, closing_only=True)
    assert carrier.sent == []
    carrier.answer = dict(
        ACS_ANSWER,
        values={"Example.SSID": {"value": "new-name", "type": "xsd:string"}},
    )
    desired.carry_remote_access(db, opened=False, **ask)
    desired.run_devices(opener(db), carrier, tenant, NOW, closing_only=True)
    assert [sent[1] for sent in carrier.sent] == ["parameters.set"]
