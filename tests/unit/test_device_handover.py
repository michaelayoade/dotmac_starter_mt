"""A device that changes hands, its sealed values and its place on an OLT.

Written from the safety points, with made-up recorded device answers.
"""

from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from dotmac_kernel.audit_record import _steps_by_action
from dotmac_kernel.contributions import (
    Check,
    Contribution,
    ContributionError,
    ContributionRegistry,
    Partner,
    install_contributions,
)
from dotmac_kernel.models import Base, Tenant
from dotmac_kernel.modules import ModuleManifest
from dotmac_network_control import desired, sending, settings
from dotmac_network_control.manifest import module as network_module
from dotmac_network_control.models import (
    DEVICE_MODELS,
    ChangeStatus,
    Custody,
    DeviceAccess,
    DeviceChange,
    DeviceSecret,
    DeviceSection,
    SendPolicy,
)
from dotmac_network_control.sections import SectionError, section_of
from dotmac_pon_access import service as pon
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

NOW = datetime(2030, 1, 1, tzinfo=UTC)
NAME, KEY = "Example.SSID", "Example.KeyPassphrase"
PARAMETERS = {"parameters": {NAME: {"value": "pack-name", "type": "xsd:string"}}}


class Carrier:
    def __init__(self):
        self.sent, self.secrets, self.withdrawn = [], [], []
        self.tasks, self.ended, self.silent = [], "done", False

    def read(self, open_session, tenant_id, connection, capability_id, payload):
        if self.silent:
            raise LookupError("no_answer")
        if capability_id == "acs.task.read.v1":
            return {"tasks": self.tasks}
        if capability_id == "acs.device.find.v1":
            return {"devices": [{"last_bootstrap": "then"}]}
        return {"values": {NAME: {"value": "old"}}, "read_from": "device"}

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
        self.sent.append((operation, dict(body)))
        self.secrets.append(secrets)
        return str(uuid4())

    def outcome(self, db, tenant_id, operation_ref):
        return self.ended

    def why(self, db, tenant_id, operation_ref):
        return "another_login" if self.ended == "refused" else ""

    def withdraw(self, db, tenant_id, operation_ref):
        self.withdrawn.append(operation_ref)


@pytest.fixture(autouse=True)
def nobody_holds_back():
    install_contributions(ContributionRegistry([network_module]))


@pytest.fixture
def held(monkeypatch):
    from cryptography.fernet import Fernet

    monkeypatch.setenv("SETTINGS_ENCRYPTION_KEY", Fernet.generate_key().decode())
    said = {spec.key: spec.default for spec in settings.SPECS}
    said["reset_probe_parameter"] = "Example.Version"
    said["wifi_name_parameters"] = NAME
    said["wifi_key_parameters"] = KEY
    for module in (desired, sending):
        monkeypatch.setattr(module, "_setting", lambda db, tenant, spec: said[spec.key])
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


def customer_device(db, tenant):
    sends(db, tenant, connection="acs")
    access = desired.attach(
        db,
        tenant_id=tenant,
        device_ref="SERIAL0001",
        device_type="acs",
        connection="acs",
        remote_ref="example-device",
    )
    section = desired.set_wanted(
        db,
        tenant_id=tenant,
        access_id=access,
        section="configuration",
        wanted=PARAMETERS,
        writer="pon_access",
        actor_ref="person-1",
        now=NOW,
    )
    return access, section


def waiting_change(db, tenant, carrier, section):
    assert desired.look(opener(db), carrier, tenant, section, NOW)
    change = desired.plan_change(
        db, tenant_id=tenant, section_id=section, requested_by="p", now=NOW
    )
    desired.move_change(db.get(DeviceChange, change), ChangeStatus.APPROVED)
    assert desired.send(db, carrier, tenant_id=tenant, change_id=change)
    return change


def take_back(db, tenant, carrier, holder="subject-1"):
    desired.release(
        db,
        carrier,
        tenant_id=tenant,
        device_ref="serial0001",
        holder=holder,
        now=NOW,
    )


def received(db, tenant):
    desired.receive(db, tenant_id=tenant, device_ref="SERIAL0001", now=NOW)


def ready(db, tenant, holder="subject-2"):
    return desired.hand_to(
        db, tenant_id=tenant, device_ref="SERIAL0001", holder=holder, now=NOW
    )


def customer_device_wish(db, tenant, access):
    desired.set_wanted(
        db,
        tenant_id=tenant,
        access_id=access,
        section="configuration",
        wanted=PARAMETERS,
        writer="pon_access",
        actor_ref="p",
        now=NOW,
    )


def test_off_service_withdraws_what_waits_and_touches_nothing_else(db, held):
    tenant, carrier = uuid4(), Carrier()
    access, section = customer_device(db, tenant)
    carrier.ended = "waiting"
    waiting_change(db, tenant, carrier, section)
    desired.customer_wifi(
        db,
        tenant_id=tenant,
        access_id=access,
        name="old-home",
        key="old-key-123",
        now=NOW,
    )
    sent = len(carrier.sent)
    take_back(db, tenant, carrier)
    assert len(carrier.withdrawn) == 1
    desired.run_devices(opener(db), carrier, tenant, NOW)
    assert len(carrier.sent) == sent
    assert db.scalars(select(DeviceSecret)).all()
    assert db.get(DeviceSection, section).wanted
    assert not ready(db, tenant)
    with pytest.raises(desired.DeviceError, match="cleared"):
        customer_device_wish(db, tenant, access)
    # a mistake is put right: the same holder gets it back as it was
    assert ready(db, tenant, "subject-1")
    assert db.get(DeviceAccess, access).custody is Custody.OK


def test_received_back_clears_resets_and_only_then_goes_to_another(db, held):
    tenant, carrier = uuid4(), Carrier()
    access, section = customer_device(db, tenant)
    take_back(db, tenant, carrier)
    received(db, tenant)
    carrier.ended = "waiting"
    for _ in range(2):
        desired.confirm_cleared(opener(db), carrier, tenant, access)
    assert [op for op, _ in carrier.sent] == ["device.factory_reset"]
    assert db.get(DeviceSection, section).wanted == ""
    assert not ready(db, tenant, "subject-1")
    carrier.ended = "done"
    desired.confirm_cleared(opener(db), carrier, tenant, access)
    assert ready(db, tenant)


def test_with_automatic_reset_off_a_person_resets_it(db, held):
    tenant, carrier = uuid4(), Carrier()
    held["reset_on_release"] = False
    access, _ = customer_device(db, tenant)
    take_back(db, tenant, carrier)
    received(db, tenant)
    desired.confirm_cleared(opener(db), carrier, tenant, access)
    assert db.get(DeviceAccess, access).custody is Custody.TO_LOOK_AT
    assert carrier.sent == []
    assert not ready(db, tenant)


def test_correcting_a_wrong_assignment_never_resets(db, held):
    tenant, carrier = uuid4(), Carrier()
    access, section = customer_device(db, tenant)
    desired.correct(
        db, carrier, tenant_id=tenant, device_ref="SERIAL0001", holder="subject-2"
    )
    desired.run_devices(opener(db), carrier, tenant, NOW)
    assert carrier.sent == []
    assert db.get(DeviceSection, section).wanted == ""
    assert db.get(DeviceAccess, access).custody is Custody.OK


def test_a_device_without_a_connection_is_held_too(db, held):
    tenant = uuid4()
    take_back(db, tenant, Carrier())
    assert not ready(db, tenant)


def _refusing(**_said):
    return "not with a customer"


def _broken(**_said):
    raise RuntimeError("no answer")


@pytest.mark.parametrize("ask", [_refusing, _broken])
def test_a_check_that_says_no_or_cannot_say_stops_the_send(db, held, monkeypatch, ask):
    tenant, carrier = uuid4(), Carrier()
    _, section = customer_device(db, tenant)
    monkeypatch.setattr(
        desired,
        "active_contributions",
        lambda point: (Check("other", lambda db, **said: ask(**said)),),
    )
    assert desired.look(opener(db), carrier, tenant, section, NOW)
    change = desired.plan_change(
        db, tenant_id=tenant, section_id=section, requested_by="p", now=NOW
    )
    row = db.get(DeviceChange, change)
    desired.move_change(row, ChangeStatus.APPROVED)
    assert not desired.send(db, carrier, tenant_id=tenant, change_id=change)
    assert row.state is ChangeStatus.NOT_SENT and row.reason
    assert carrier.sent == []


@pytest.mark.parametrize(
    "tasks,silent", [([{"name": "setParameterValues"}], False), ([], True)]
)
def test_what_the_acs_cannot_confirm_stays_to_look_at(db, held, tasks, silent):
    tenant, carrier = uuid4(), Carrier()
    access, _ = customer_device(db, tenant)
    take_back(db, tenant, carrier)
    received(db, tenant)
    carrier.tasks, carrier.silent = tasks, silent
    desired.confirm_cleared(opener(db), carrier, tenant, access)
    assert db.get(DeviceAccess, access).custody is Custody.TO_LOOK_AT
    assert not ready(db, tenant)
    assert carrier.sent == []


def test_a_key_is_nowhere_but_sealed_until_it_is_handed_over(db, held):
    tenant, carrier = uuid4(), Carrier()
    access, section = customer_device(db, tenant)
    desired.customer_wifi(
        db,
        tenant_id=tenant,
        access_id=access,
        name="my-home",
        key="my-key-12345",
        now=NOW,
    )
    desired.run_devices(opener(db), carrier, tenant, NOW)
    # the customer's own change waits for nobody and takes the pack's place
    ((operation, body),) = carrier.sent
    assert operation == "parameters.set"
    assert "set" not in body
    assert sorted(carrier.secrets[0].values()) == ["my-home", "my-key-12345"]
    change = db.scalars(select(DeviceChange)).one()
    row = db.get(DeviceSection, section)
    for kept in (change.steps, row.wanted, row.seen, row.difference, str(body)):
        assert "my-key-12345" not in (kept or "")
    view = desired.customer_wifi_view(db, tenant_id=tenant, access_id=access)
    assert view == {"name": "my-home", "key_set": True}


def test_a_key_changed_after_planning_is_not_sent(db, held):
    tenant, carrier = uuid4(), Carrier()
    access, section = customer_device(db, tenant)
    held["change_needs_approval"] = True
    secret = desired.add_secret(db, tenant_id=tenant, access_id=access, path=KEY)
    from dotmac_kernel.record_secrets import put_secret

    put_secret(db.get(DeviceSecret, secret), "value_secret_sealed", "first-key-1")
    desired.look(opener(db), carrier, tenant, section, NOW)
    change = desired.plan_change(
        db, tenant_id=tenant, section_id=section, requested_by="p", now=NOW
    )
    row = db.get(DeviceChange, change)
    assert row.state is ChangeStatus.APPROVAL
    desired.move_change(row, ChangeStatus.APPROVED)
    put_secret(db.get(DeviceSecret, secret), "value_secret_sealed", "second-key-2")
    assert not desired.send(db, carrier, tenant_id=tenant, change_id=change)
    assert row.state is ChangeStatus.CANCELLED
    assert carrier.sent == []


@pytest.mark.parametrize("key", ["short", "x" * 64, "naïve-key-123"])
def test_a_key_that_is_no_wifi_key_is_refused(db, held, key):
    tenant = uuid4()
    access, _ = customer_device(db, tenant)
    with pytest.raises(desired.DeviceError):
        desired.customer_wifi(
            db, tenant_id=tenant, access_id=access, name=None, key=key, now=NOW
        )


def test_a_device_is_not_assigned_when_it_is_not_known_how_to_clear_it(monkeypatch):
    def unknown(point):
        raise ContributionError("none installed")

    monkeypatch.setattr(pon, "active_contributions", unknown)
    with pytest.raises(pon.PonAccessConflict, match="cleared"):
        pon._hand_over()


ONT = "olt_ont:0/1/2:5"
WISH = {
    "serial": "SERIAL0001",
    "line_profile": 10,
    "service_profile": 20,
    "vlan": 100,
    "user_vlan": 100,
    "traffic_profile": 7,
}


def listed(serial):
    rows = [] if serial is None else [{"ref": "0/1/2 5", "serial": serial}]
    return {"onts": {"readable": True, "value": rows}}


def test_an_olt_place_is_registered_changed_and_removed():
    part = section_of(ONT)
    part.check(WISH)
    empty = part.observed(listed(None), WISH)
    assert part.steps(WISH, empty)[0].operation == "ont.add"
    there = part.observed(listed("SERIAL0001"), WISH)
    assert part.steps(WISH, there)[0].operation == "ont.profile"
    there["applied"] = {"line_profile": 10, "service_profile": 20}
    # registered from here without a service port: finished, not redone
    assert part.steps(WISH, there)[0].operation == "ont.add"
    there["applied"] = {k: v for k, v in WISH.items() if k != "serial"}
    assert part.differences(WISH, there) == []
    gone = {"serial": "SERIAL0001", "absent": True}
    removal = part.steps(gone, there)[0]
    assert removal.operation == "ont.remove"
    assert removal.input["expect"] == {"serial": "SERIAL0001"}


def test_another_customers_device_in_the_place_is_not_touched():
    part = section_of(ONT)
    other = part.observed(listed("SERIAL0002"), WISH)
    with pytest.raises(SectionError, match="another device"):
        part.differences(WISH, other)
    assert part.differences({"serial": "SERIAL0001", "absent": True}, other) == []


def test_a_move_leaves_the_old_place_first(db, held):
    tenant = uuid4()
    access = desired.attach(
        db,
        tenant_id=tenant,
        device_ref="olt-1",
        device_type="olt",
        connection="olts",
        address="192.0.2.20",
    )
    new = desired.move_ont(
        db,
        tenant_id=tenant,
        access_id=access,
        old="0/1/2:5",
        new="0/1/3:1",
        wanted=WISH,
        actor_ref="p",
        now=NOW,
    )
    row = db.get(DeviceSection, new)
    row.seen, row.seen_at = json.dumps({"absent": True}), NOW
    with pytest.raises(desired.DeviceError, match="old place"):
        desired.plan_change(
            db, tenant_id=tenant, section_id=new, requested_by="p", now=NOW
        )


def test_an_olt_change_is_planned_and_not_sent(db, held):
    tenant, carrier = uuid4(), Carrier()
    sends(db, tenant, connection="olts")
    access = desired.attach(
        db,
        tenant_id=tenant,
        device_ref="olt-1",
        device_type="olt",
        connection="olts",
        address="192.0.2.20",
    )
    section = desired.set_wanted(
        db,
        tenant_id=tenant,
        access_id=access,
        section=ONT,
        wanted=WISH,
        writer="network_control",
        actor_ref="p",
        now=NOW,
    )
    row = db.get(DeviceSection, section)
    row.seen, row.seen_at = json.dumps({"absent": True}), NOW
    change = desired.plan_change(
        db, tenant_id=tenant, section_id=section, requested_by="p", now=NOW
    )
    planned = db.get(DeviceChange, change)
    desired.move_change(planned, ChangeStatus.APPROVED)
    assert not desired.send(db, carrier, tenant_id=tenant, change_id=change)
    assert planned.state is ChangeStatus.NOT_SENT
    assert "not sent" in planned.reason
    assert carrier.sent == []


ROW = "router_row:ppp_secret:example"


class RouterCarrier(Carrier):
    def read(self, open_session, tenant_id, connection, capability_id, payload):
        fields = {".id": "*1", "name": "example", "password": "shown-by-router"}
        return {"rows": [{"key": "example", "ours": True, "fields": fields}]}


def test_a_router_row_password_is_sealed_and_handed_over_by_reference(db, held):
    tenant, carrier = uuid4(), RouterCarrier()
    sends(db, tenant, connection="routers")
    access = desired.attach(
        db,
        tenant_id=tenant,
        device_ref="router-1",
        device_type="routeros",
        connection="routers",
        address="192.0.2.30",
    )
    section = desired.set_wanted(
        db,
        tenant_id=tenant,
        access_id=access,
        section=ROW,
        wanted={"values": {"name": "example"}},
        writer="network_control",
        actor_ref="p",
        now=NOW,
    )
    secret = desired.add_secret(
        db, tenant_id=tenant, access_id=access, path=f"{ROW}:password"
    )
    from dotmac_kernel.record_secrets import put_secret

    put_secret(db.get(DeviceSecret, secret), "value_secret_sealed", "row-key-123")
    assert desired.look(opener(db), carrier, tenant, section, NOW)
    assert "shown-by-router" not in db.get(DeviceSection, section).seen
    change = desired.plan_change(
        db, tenant_id=tenant, section_id=section, requested_by="p", now=NOW
    )
    row = db.get(DeviceChange, change)
    assert "row-key-123" not in row.steps
    desired.move_change(row, ChangeStatus.APPROVED)
    assert desired.send(db, carrier, tenant_id=tenant, change_id=change)
    ((_, body),) = carrier.sent
    assert body["values"]["password"] == {"secret_ref": "value0"}
    assert carrier.secrets == [{"value0": "row-key-123"}]


def accounts(account):
    """Stands in for whoever keeps services."""
    return ContributionRegistry(
        [
            network_module,
            ModuleManifest(
                code="example_services",
                version="0.1.0a1",
                core=False,
                works_with=("network_control",),
                contributions=(
                    Contribution(
                        desired.SERVICE_ACCOUNT,
                        Partner("example_services", lambda db, tenant, ref: account),
                    ),
                ),
            ),
        ]
    )


def test_the_customer_account_comes_from_the_service_and_ends_with_it(db, held):
    tenant, account = uuid4(), uuid4()
    install_contributions(accounts(account))
    access, _ = customer_device(db, tenant)
    assert desired.hand_to(
        db,
        tenant_id=tenant,
        device_ref="SERIAL0001",
        holder="subject-1",
        now=NOW,
    )
    assert db.get(DeviceAccess, access).account_id == account
    take_back(db, tenant, Carrier())
    assert db.get(DeviceAccess, access).account_id is None


def sends(db, tenant, mode="all", only_writer=True, connection=""):
    """A person turned sending on for the connection."""
    found = sending.policy_made(db, tenant, connection)
    found.mode, found.only_writer = mode, only_writer
    db.flush()
    return found


def changes(db, tenant):
    return db.scalars(
        select(DeviceChange).where(DeviceChange.tenant_id == tenant)
    ).all()


def want(db, tenant, login, on, kind="home", attributes=None):
    return desired.want_login(
        db,
        tenant_id=tenant,
        login_id=login,
        username="example-login",
        secret_version=1,
        on=on,
        service_kind=kind,
        decision_ref=f"service:example:{'on' if on else 'off'}",
        actor_ref="p",
        now=NOW,
        attributes=attributes,
    )


@pytest.mark.parametrize("attributes", [{}, {"rate_limit": "0k/2000k"}])
def test_a_login_without_a_speed_is_not_sent_and_says_so(db, held, attributes):
    tenant, login = uuid4(), uuid4()
    said = want(db, tenant, login, on=True, attributes=attributes)
    assert said == "not sent: no speed is set for this login"
    desired.run_devices(opener(db), Carrier(), tenant, NOW)
    assert db.scalar(select(DeviceChange).where(DeviceChange.tenant_id == tenant)) is (
        None
    )


def test_the_rate_limit_goes_with_the_login(db, held):
    tenant, login = uuid4(), uuid4()
    sends(db, tenant)
    want(db, tenant, login, on=True, attributes={"rate_limit": "500k/2000k"})
    desired.run_devices(opener(db), Carrier(), tenant, NOW)
    change = db.scalar(select(DeviceChange).where(DeviceChange.tenant_id == tenant))
    assert '"key": "rate_limit", "value": "500k/2000k"' in change.steps


class Closed(Carrier):
    def send(self, *args, **kwargs):
        raise ValueError("no_connection")


def test_a_change_not_sent_is_tried_again_after_a_wait(db, held):
    tenant, login = uuid4(), uuid4()
    sends(db, tenant)
    want(db, tenant, login, on=True, attributes={"rate_limit": "500k/2000k"})
    for _ in range(2):
        desired.run_devices(opener(db), Closed(), tenant, NOW)
    assert [c.state for c in changes(db, tenant)] == [ChangeStatus.NOT_SENT]
    later = NOW + timedelta(hours=1)
    # one run looks again, the next plans
    for _ in range(2):
        desired.run_devices(opener(db), Closed(), tenant, later)
    assert len(changes(db, tenant)) == 2


def test_nothing_is_planned_while_sending_is_off(db, held):
    tenant, login, carrier = uuid4(), uuid4(), Carrier()
    said = want(db, tenant, login, on=False)
    assert said == sending.SHOWN_ONLY
    for _ in range(2):
        desired.run_devices(opener(db), carrier, tenant, NOW)
    assert changes(db, tenant) == []
    assert carrier.sent == []


@pytest.mark.parametrize("mode", ["chosen", "all"])
def test_a_login_not_chosen_or_not_taken_over_is_sent_nothing(db, held, mode):
    tenant, login = uuid4(), uuid4()
    sends(db, tenant, mode=mode, only_writer=False)
    said = want(db, tenant, login, on=False)
    assert said == (sending.NOT_CHOSEN if mode == "chosen" else sending.NOT_ADOPTED)
    desired.run_devices(opener(db), Carrier(), tenant, NOW)
    assert changes(db, tenant) == []


def test_past_the_limit_the_server_stops_and_putting_back_still_goes(db, held):
    tenant, carrier = uuid4(), Carrier()
    held["login_harm_limit_number"] = 1
    found = sends(db, tenant)
    first, second = uuid4(), uuid4()
    for login, name in ((first, "one"), (second, "two")):
        desired.want_login(
            db,
            tenant_id=tenant,
            login_id=login,
            username=name,
            secret_version=1,
            on=False,
            service_kind="home",
            decision_ref="service:example:off",
            actor_ref="p",
            now=NOW,
        )
    desired.run_devices(opener(db), carrier, tenant, NOW)
    assert carrier.sent == []
    assert found.stopped_why == sending.OVER
    access = db.scalar(
        select(DeviceAccess).where(DeviceAccess.device_ref == f"login:{first}")
    )
    part = db.scalar(select(DeviceSection).where(DeviceSection.access_id == access.id))
    part.applied = '{"on": false}'
    assert sending.may_go(db, access, sending.RESTORE) == ""


def test_a_switch_off_for_non_payment_wished_while_not_allowed_is_never_sent(db, held):
    tenant, login = uuid4(), uuid4()
    found = sends(db, tenant)
    said = desired.want_login(
        db,
        tenant_id=tenant,
        login_id=login,
        username="example-login",
        secret_version=1,
        on=False,
        service_kind="home",
        decision_ref="service:example:off",
        actor_ref="p",
        now=NOW,
        unpaid=True,
    )
    assert said == sending.HELD
    found.unpaid_off = True
    # still nobody says this company charges
    desired.run_devices(opener(db), Carrier(), tenant, NOW)
    assert changes(db, tenant) == []


def test_ending_the_running_session_is_set_per_kind_of_service(db, held):
    tenant, login = uuid4(), uuid4()
    held["login_end_session_kinds"] = "business, home"
    want(db, tenant, login, on=False)
    part = db.scalar(select(DeviceSection).where(DeviceSection.tenant_id == tenant))
    assert '"end_session": true' in part.wanted


def test_only_a_device_waiting_for_a_person_is_looked_at(db, held):
    tenant = uuid4()
    held["reset_on_release"] = False
    customer_device(db, tenant)
    assert desired.waiting_for_a_person(db, tenant, "SERIAL0001") is None
    take_back(db, tenant, Carrier())
    states = desired.custody_of(db, tenant, ["serial0001"])
    assert states == {"SERIAL0001": "off_service"}


def test_no_password_is_given_while_nothing_is_sent(db, held):
    tenant, login = uuid4(), uuid4()
    want(db, tenant, login, on=True)
    desired.run_devices(opener(db), Carrier(), tenant, NOW)
    with pytest.raises(desired.DeviceError):
        desired.login_secret(
            db,
            tenant_id=tenant,
            credential_id=f"{tenant}:{login}",
            secret_version=1,
            projection_request_ref="service:example:on",
        )


def test_with_services_networking_off_no_password_is_given(db, held):
    """Only network control is installed here, as with services, network
    access or network control's link off: nobody contributes the password
    (D-435)."""
    tenant, login = uuid4(), uuid4()
    sends(db, tenant)
    want(db, tenant, login, on=True, attributes={"rate_limit": "500k/2000k"})
    desired.run_devices(opener(db), Carrier(), tenant, NOW)
    (change,) = changes(db, tenant)
    asked = json.loads(change.steps)["input"]
    with pytest.raises(desired.DeviceError, match="nobody holds login passwords"):
        desired.login_secret(
            db,
            tenant_id=tenant,
            credential_id=asked["credential_id"],
            secret_version=asked["secret_version"],
            projection_request_ref=asked["projection_request_ref"],
        )


def test_an_upgraded_or_new_connection_sends_nothing(db, held):
    tenant = uuid4()
    access = desired.attach(
        db,
        tenant_id=tenant,
        device_ref="SERIAL0009",
        device_type="acs",
        connection="acs",
        remote_ref="made-up-id",
    )
    command = f"device-reset:{access}:"
    capability = "acs.device.factory_reset.v1"
    assert sending.gate(db, tenant, "acs", capability, command) == sending.SHOWN_ONLY
    found = sends(db, tenant, mode="chosen", connection="acs")
    assert sending.gate(db, tenant, "acs", capability, command) == sending.NOT_CHOSEN
    found.mode = "all"
    assert sending.gate(db, tenant, "acs", capability, command) == ""
    sending.stop_all(db, tenant)
    assert sending.BY_PERSON in sending.gate(db, tenant, "acs", capability, command)


@pytest.mark.parametrize("said", [None, 1])
def test_only_a_clear_yes_says_the_company_charges(db, monkeypatch, said):
    monkeypatch.setattr(
        sending, "_entries", lambda point: [Partner("x", lambda db, tenant: said)]
    )
    assert sending.charging(db, uuid4()) is False


def test_a_question_that_fails_is_not_a_no(db, monkeypatch):
    def answer(db, tenant):
        raise RuntimeError("made up")

    monkeypatch.setattr(sending, "_entries", lambda point: [Partner("x", answer)])
    with pytest.raises(sending.ChargingUnknown):
        sending.charging(db, uuid4())


def test_who_we_switched_off_is_put_back_on_whatever_is_chosen(db, held):
    tenant, login = uuid4(), uuid4()
    found = sends(db, tenant)
    want(db, tenant, login, on=True, attributes={"rate_limit": "500k/2000k"})
    access = db.scalar(select(DeviceAccess).where(DeviceAccess.tenant_id == tenant))
    part = db.scalar(select(DeviceSection).where(DeviceSection.tenant_id == tenant))
    access.adopted_at, part.applied = NOW, '{"on": false}'
    found.mode = "back"
    assert sending.why_not(db, access, part) == ""
    access.adopted_at = None
    assert sending.why_not(db, access, part) == sending.SHOWN_ONLY


def test_a_removed_block_counts_as_harm():
    had = {"on": True, "attributes": {"framed_route": ["10.9.0.0/29 1"]}}
    assert sending.harm_of("login", {"on": True, "attributes": {}}, had) == "block"
    moved = {"on": True, "attributes": {"framed_route": ["10.9.0.0/29 5"]}}
    assert sending.harm_of("login", moved, had) == ""


def test_after_a_stop_a_person_can_let_only_putting_back_go(db, held):
    tenant, login = uuid4(), uuid4()
    found = sends(db, tenant)
    want(db, tenant, login, on=True, attributes={"rate_limit": "500k/2000k"})
    access = db.scalar(select(DeviceAccess).where(DeviceAccess.tenant_id == tenant))
    part = db.scalar(select(DeviceSection).where(DeviceSection.tenant_id == tenant))
    access.adopted_at, part.applied = NOW, '{"on": false}'
    sending.stop_all(db, tenant)
    assert found.waiting_back == 1
    assert sending.may_go(db, access, sending.RESTORE).endswith(sending.BY_PERSON)
    assert sending.only_back(db, found)
    assert sending.may_go(db, access, sending.RESTORE) == ""
    assert sending.may_go(db, access, "off").endswith(sending.ONLY_BACK)


def test_what_the_olt_says_of_an_ont_is_kept_to_be_seen():
    part = section_of("olt_ont:0/1/2:3")
    entry = {"ref": "0/1/2 3", "serial": "ABCD12345678", "run_state": "online"}
    answer = {"onts": {"readable": True, "value": [entry]}}
    assert part.observed(answer, {}) == {
        "serial": "ABCD12345678",
        "run_state": "online",
    }


def test_nothing_is_nothing_even_for_who_waits_to_be_put_back(db, held):
    tenant, login = uuid4(), uuid4()
    found = sends(db, tenant)
    want(db, tenant, login, on=True, attributes={"rate_limit": "500k/2000k"})
    access = db.scalar(select(DeviceAccess).where(DeviceAccess.tenant_id == tenant))
    part = db.scalar(select(DeviceSection).where(DeviceSection.tenant_id == tenant))
    access.adopted_at, part.applied = NOW, '{"on": false}'
    found.mode = "nothing"
    assert sending.why_not(db, access, part) == sending.SHOWN_ONLY


@pytest.mark.parametrize(
    ("had", "given", "harm"),
    [
        ({"framed_ipv4_address": "192.0.2.5"}, {}, "address"),
        ({"delegated_ipv6_prefix": "2001:db8::/56"}, {}, "address"),
        (
            {"rate_limit": "5k/5k 0/0 0/0 0/0 8 2k/2k"},
            {"rate_limit": "5k/5k"},
            "slower",
        ),
        (
            {"framed_ipv4_address": "192.0.2.5"},
            {"framed_ipv4_address": "192.0.2.5"},
            "",
        ),
    ],
)
def test_losing_what_a_customer_has_is_harm(had, given, harm):
    applied = {"on": True, "attributes": had}
    wanted = {"on": True, "attributes": given}
    assert sending.harm_of("login", wanted, applied) == harm


def test_a_refusal_says_why_in_words(db, held):
    tenant, login, carrier = uuid4(), uuid4(), Carrier()
    carrier.ended = "refused"
    sends(db, tenant)
    want(db, tenant, login, on=True, attributes={"rate_limit": "500k/2000k"})
    for _ in range(3):
        desired.run_devices(opener(db), carrier, tenant, NOW)
    assert changes(db, tenant)[0].reason == desired.REFUSALS["another_login"]


def test_a_login_renamed_since_it_was_taken_over_is_not_given_back(db, held):
    tenant, login = uuid4(), uuid4()
    sends(db, tenant, only_writer=False)
    want(db, tenant, login, on=True, attributes={"rate_limit": "500k/2000k"})
    access = db.scalar(select(DeviceAccess).where(DeviceAccess.tenant_id == tenant))
    part = db.scalar(select(DeviceSection).where(DeviceSection.access_id == access.id))
    access.adopted_at = NOW
    part.applied = '{"username": "renamed-login"}'
    # a change as it stood after being carried out: born so only with the table open
    with _steps_by_action([], [DeviceChange.__table__]):
        db.add(
            DeviceChange(
                tenant_id=tenant,
                access_id=access.id,
                section_id=part.id,
                title="example",
                state=ChangeStatus.DONE,
                steps=json.dumps(
                    {
                        "operation": "projection.take_over",
                        "accepts": {"username": "old"},
                    }
                ),
                before_at=NOW,
                requested_by="take_over",
                sent_at=NOW,
            )
        )
        db.flush()
    with pytest.raises(desired.DeviceError, match="old name"):
        desired.give_back(db, tenant_id=tenant, access_id=access.id, now=NOW)


def test_a_swapped_device_gets_the_wifi_it_had(db, held):
    tenant = uuid4()
    customer_device(db, tenant)
    old = desired.access_id_of(db, tenant, "SERIAL0001")
    desired.customer_wifi(
        db,
        tenant_id=tenant,
        access_id=old,
        name="example-home",
        key="example-key-1",
        now=NOW,
    )
    desired.carry_wifi(
        db, tenant_id=tenant, old_ref="SERIAL0001", new_ref="SERIAL0002", now=NOW
    )
    new = desired.access_id_of(db, tenant, "SERIAL0002")
    assert desired.customer_wifi_view(db, tenant_id=tenant, access_id=new) == {
        "name": "example-home",
        "key_set": True,
    }


def test_a_login_that_changed_hands_is_ended_once_the_new_password_is_taken(
    db, held, monkeypatch
):
    tenant, login = uuid4(), uuid4()
    monkeypatch.setattr(desired, "_running", lambda *a: [("192.0.2.1", "s1")])
    speed = {"rate_limit": "500k/2000k"}
    want(db, tenant, login, on=True, attributes=speed)
    desired.changed_hands(db, tenant, login, 1)
    # a later wish keeps the mark, and nothing is ended at the press
    want(db, tenant, login, on=True, attributes={"rate_limit": "1k/1k"})
    part = db.scalar(select(DeviceSection).where(DeviceSection.tenant_id == tenant))
    assert '"changed_hands": 1' in part.wanted

    def sessions():
        return [
            row.section
            for row in db.scalars(
                select(DeviceSection).where(DeviceSection.tenant_id == tenant)
            )
            if row.section.startswith("login_session:") and row.wanted
        ]

    accepts = {"username": "example-login", "on": True, "secret_version": 0}
    desired._end_former(db, tenant, part, accepts, NOW)
    assert sessions() == []  # the server still has the old password
    desired._end_former(db, tenant, part, {**accepts, "secret_version": 1}, NOW)
    assert sessions() == ["login_session:192.0.2.1/s1"]
    assert "changed_hands" not in part.wanted

    # reported only later: asked once more, after the time, for those begun by then
    asked = []
    monkeypatch.setattr(
        desired, "_running", lambda *a: asked.append(a[3]) or [("192.0.2.1", "s2")]
    )
    assert desired.end_reported_late(db, tenant, NOW + timedelta(minutes=1)) == 0
    assert desired.end_reported_late(db, tenant, NOW + timedelta(hours=1)) == 1
    assert asked == [NOW]
    assert "login_session:192.0.2.1/s2" in sessions()
    assert "changed_taken" not in part.wanted


@pytest.mark.parametrize(
    ("what", "value"),
    [
        ("address", "100.64.0.1"),
        ("address", "home"),
        ("mask", "255.0.255.0"),
        ("dns", ""),
        ("dns", "one,two"),
    ],
)
def test_a_home_network_value_that_is_not_one_is_refused(what, value) -> None:
    check = desired.CUSTOMER_LAN[what][1]
    with pytest.raises(desired.DeviceError):
        check(value)


def test_home_network_values_are_written_one_way() -> None:
    assert desired.CUSTOMER_LAN["mask"][1]("24") == "255.255.255.0"
    assert desired.CUSTOMER_LAN["dns"][1](" 192.0.2.1 ,192.0.2.2") == (
        "192.0.2.1,192.0.2.2"
    )
