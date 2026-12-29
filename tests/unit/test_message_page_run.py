"""Through the real run: a router found not ready turns the message page into
the ordinary refusal."""

from __future__ import annotations

import json
from datetime import timedelta
from uuid import uuid4

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_network_control import desired, message_page, sending
from dotmac_network_control.models import DeviceAccess, DeviceSection
from sqlalchemy import select

from tests.unit.test_device_changes import NOW, Carrier, db, held, opener, router

__all__ = ["db", "held"]


def test_a_router_found_not_ready_ends_the_message_page(db, held, monkeypatch):
    monkeypatch.setattr(
        message_page,
        "seen_servers",
        stand_in(message_page.seen_servers, lambda *a: (set(), set())),
    )
    monkeypatch.setattr(
        message_page, "_clients", stand_in(message_page._clients, lambda *a: set())
    )
    tenant = uuid4()
    router(db, tenant)
    found = db.scalar(select(DeviceAccess).where(DeviceAccess.tenant_id == tenant))
    found.message_page_checked_at, found.message_page_list = NOW, "suspended"
    found.gives_no_ipv6 = True
    held["nonpayment_form"] = "message_page"
    desired.want_login(
        db,
        tenant_id=tenant,
        login_id=uuid4(),
        username="made-up",
        secret_version=1,
        on=False,
        service_kind="internet",
        decision_ref="decision-1",
        actor_ref="p",
        now=NOW,
        unpaid=True,
    )

    def login():
        row = db.scalar(select(DeviceSection).where(DeviceSection.section == "login"))
        return json.loads(row.wanted)

    assert login()["off_as"] == "message_page"
    assert login()["page"] == {"address_list": "suspended", "rate_limit": "512k/512k"}
    # its rules are read again and there are none
    found.message_page_checked_at = None
    desired.run_devices(opener(db), Carrier({"rows": []}), tenant, NOW)
    assert login()["off_as"] == "refuse"
    assert "page" not in login()


def test_eleven_customers_leave_the_page_and_their_sessions_are_ended(
    db, held, monkeypatch
):
    """Off and staying off: the limit of one holds none of them back."""
    monkeypatch.setattr(
        message_page,
        "seen_servers",
        stand_in(message_page.seen_servers, lambda *a: (set(), set())),
    )
    monkeypatch.setattr(
        message_page, "_clients", stand_in(message_page._clients, lambda *a: set())
    )
    monkeypatch.setattr(sending, "unpaid_allowed", lambda *a: True)
    monkeypatch.setattr(desired, "_running", lambda *a: [("192.0.2.10", "s-1")])
    held["nonpayment_form"], held["login_harm_limit_number"] = "message_page", 1
    tenant, carrier = uuid4(), Carrier({"rows": []})
    router(db, tenant)
    policy = sending.policy_made(db, tenant, "")
    policy.mode, policy.only_writer = "all", True
    found = db.scalar(select(DeviceAccess).where(DeviceAccess.tenant_id == tenant))
    found.message_page_checked_at, found.message_page_list = NOW, "suspended"
    found.gives_no_ipv6 = True
    for number in range(11):
        login = uuid4()
        desired.want_login(
            db,
            tenant_id=tenant,
            login_id=login,
            username=f"made-up-{number}",
            secret_version=1,
            on=False,
            service_kind="internet",
            decision_ref="decision-1",
            actor_ref="p",
            now=NOW,
            unpaid=True,
        )
        access = db.scalar(
            select(DeviceAccess).where(DeviceAccess.device_ref == f"login:{login}")
        )
        access.adopted_at = NOW
        part = db.scalar(
            select(DeviceSection).where(DeviceSection.access_id == access.id)
        )
        wanted = json.loads(part.wanted)
        assert wanted["off_as"] == "message_page"
        # the server holds it on the page
        part.applied = json.dumps(
            {
                k: wanted[k]
                for k in ("username", "secret_version", "on", "off_as", "page")
            }
        )
    db.flush()
    found.message_page_checked_at = None  # read again: no block there
    for _ in range(3):
        desired.run_devices(opener(db), carrier, tenant, NOW)
    assert policy.stopped_why is None
    ends = [
        json.loads(part.wanted)
        for part in db.scalars(select(DeviceSection))
        if part.section.startswith("login_session:")
    ]
    assert len(ends) == 11 and all(end["stays_off"] for end in ends)


@pytest.mark.parametrize("choice", ["remove", "refuse"])
def test_another_choice_moves_those_on_the_page(db, held, monkeypatch, choice):
    monkeypatch.setattr(
        message_page,
        "seen_servers",
        stand_in(message_page.seen_servers, lambda *a: (set(), set())),
    )
    monkeypatch.setattr(
        message_page, "_clients", stand_in(message_page._clients, lambda *a: set())
    )
    tenant = uuid4()
    router(db, tenant)
    found = db.scalar(select(DeviceAccess).where(DeviceAccess.tenant_id == tenant))
    found.message_page_checked_at, found.message_page_list = NOW, "suspended"
    found.gives_no_ipv6 = True
    held["nonpayment_form"] = "message_page"
    desired.want_login(
        db,
        tenant_id=tenant,
        login_id=uuid4(),
        username="made-up",
        secret_version=1,
        on=False,
        service_kind="internet",
        decision_ref="decision-1",
        actor_ref="p",
        now=NOW,
        unpaid=True,
    )
    assert desired.on_message_page(db, tenant) == 1
    held["nonpayment_form"] = choice
    assert desired.decide_message_page(db, tenant, NOW) == 1
    assert desired.on_message_page(db, tenant) == 0


def marked(db, tenant):
    return db.scalar(select(DeviceAccess).where(DeviceAccess.tenant_id == tenant))


@pytest.mark.parametrize(
    ("takes", "none", "kept"),
    [("yes", True, ("yes", True)), ("no", "", ("no", False)), ("", "on", (None, True))],
)
def test_both_marks_are_saved_from_the_change_form(db, held, takes, none, kept):
    """The form sends every field, so an unchanged connection moves nothing."""
    tenant = uuid4()
    router(db, tenant)
    found = marked(db, tenant)
    desired.move(
        db,
        tenant_id=tenant,
        access_id=found.id,
        changes={
            "connection": found.connection,
            "address": found.address,
            "remote_ref": found.remote_ref,
            "takes_sign_ins": takes,
            "gives_no_ipv6": none,
            "sign_in_address": "",
        },
    )
    assert (found.takes_sign_ins, found.gives_no_ipv6) == kept


def unpaid(db, tenant, login, **said):
    desired.want_login(
        db,
        tenant_id=tenant,
        login_id=login,
        username="made-up",
        secret_version=1,
        on=said.get("on", False),
        service_kind="login",
        decision_ref="decision-1",
        actor_ref="p",
        now=NOW,
        unpaid=not said.get("on", False),
    )
    access = db.scalar(
        select(DeviceAccess).where(DeviceAccess.device_ref == f"login:{login}")
    )
    part = db.scalar(
        select(DeviceSection).where(
            DeviceSection.access_id == access.id, DeviceSection.section == "login"
        )
    )
    return access, part


def ends(db):
    return [
        part
        for part in db.scalars(select(DeviceSection))
        if part.section.startswith("login_session:") and part.wanted
    ]


@pytest.mark.parametrize("asked", [True, False])
def test_a_session_ends_only_after_the_refusal_is_accepted(
    db, held, monkeypatch, asked
):
    monkeypatch.setattr(sending, "unpaid_allowed", lambda *a: True)
    monkeypatch.setattr(desired, "_running", lambda *a: [("192.0.2.10", "s-1")])
    held["login_end_session_kinds"] = "login" if asked else ""
    tenant, login, carrier = uuid4(), uuid4(), Carrier({"rows": []})
    policy = sending.policy_made(db, tenant, "")
    policy.mode, policy.only_writer = "all", True
    access, _part = unpaid(db, tenant, login)
    access.adopted_at = NOW
    assert ends(db) == []  # the server has not taken the refusal yet
    for _ in range(3):
        desired.run_devices(opener(db), carrier, tenant, NOW)
    assert len(ends(db)) == (1 if asked else 0)


def test_a_session_found_after_the_refusal_is_ended_at_once(db, held, monkeypatch):
    monkeypatch.setattr(desired, "_running", lambda *a: [("192.0.2.10", "s-2")])
    tenant, login = uuid4(), uuid4()
    _access, part = unpaid(db, tenant, login)
    part.applied = json.dumps({"on": False, "off_as": "refuse"})
    db.flush()
    unpaid(db, tenant, login)
    assert len(ends(db)) == 1


def test_a_payment_saved_meanwhile_is_not_refused_again(db, held, monkeypatch):
    tenant, login = uuid4(), uuid4()
    _access, part = unpaid(db, tenant, login)

    def paid_meanwhile(*args):
        unpaid(db, tenant, login, on=True)
        return lambda: ""

    monkeypatch.setattr(desired, "_routers_why", paid_meanwhile)
    held["nonpayment_form"] = "remove"
    assert desired.decide_message_page(db, tenant, NOW) == 0
    assert json.loads(part.wanted)["on"] is True


def test_what_was_held_stays_held_when_the_choice_changes(db, held, monkeypatch):
    monkeypatch.setattr(sending, "unpaid_allowed", lambda *a: False)
    monkeypatch.setattr(
        message_page,
        "seen_servers",
        stand_in(message_page.seen_servers, lambda *a: (set(), set())),
    )
    monkeypatch.setattr(
        message_page, "_clients", stand_in(message_page._clients, lambda *a: set())
    )
    tenant, login = uuid4(), uuid4()
    held["nonpayment_form"] = "remove"
    _access, part = unpaid(db, tenant, login)
    assert part.held_at is not None
    held["nonpayment_form"] = "refuse"
    part.wanted = json.dumps(json.loads(part.wanted) | {"off_as": "message_page"})
    db.flush()
    assert desired.decide_message_page(db, tenant, NOW) == 1
    assert part.held_at is not None


def test_what_a_sign_in_server_accepts_is_read_and_kept(db, held, monkeypatch):
    monkeypatch.setattr(
        message_page, "in_use", stand_in(message_page.in_use, lambda *a: True)
    )
    tenant = uuid4()

    def read(answer):
        message_page.read_clients(
            opener(db),
            Carrier(answer),
            tenant,
            company="message_page",
            connections={"radius"},
            valid=timedelta(0),
            now=NOW + timedelta(seconds=1),
        )
        return sending.policy_made(db, tenant, "radius")

    policy = read({"clients": ["192.0.2.10"]})
    assert json.loads(policy.clients) == ["192.0.2.10"]
    # no answer: the last reading stays
    policy.clients_read_at = NOW - timedelta(days=2)
    assert json.loads(read(None).clients) == ["192.0.2.10"]
