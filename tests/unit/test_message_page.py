"""The narrowest rule wins, and nobody is sent to the message page through a
router that isn't ready for it."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from dotmac_kernel.models import Base, Tenant
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_network_control import message_page
from dotmac_network_control.models import DeviceAccess, MessagePageRule, SignIns
from dotmac_network_control.sections import _page_attributes
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

NOW = datetime(2030, 1, 2, 12, tzinfo=UTC)
DAY = timedelta(hours=24)


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_netctrl": None}},
    )
    Base.metadata.create_all(
        engine,
        tables=[Tenant.__table__, DeviceAccess.__table__, MessagePageRule.__table__],
    )
    with Session(engine) as session:
        yield session


def _rule(db, tenant, scope, target, allow):
    db.add(
        MessagePageRule(
            tenant_id=tenant,
            scope=scope,
            target_ref=target,
            allow=allow,
            grounds="made up",
        )
    )
    db.flush()


@pytest.fixture(autouse=True)
def seen(monkeypatch):
    """Where sessions were seen, as the partner would say, and what the sign-in
    server accepts; made up."""
    found: set[str] = set()
    monkeypatch.setattr(
        message_page,
        "seen_servers",
        stand_in(message_page.seen_servers, lambda *a: (found, set())),
    )
    monkeypatch.setattr(
        message_page, "_clients", stand_in(message_page._clients, lambda *a: set())
    )
    return found


def _router(db, tenant, ref, address, missing=None, read=NOW, takes=None):
    db.add(
        DeviceAccess(
            tenant_id=tenant,
            device_ref=ref,
            device_type="routeros",
            connection="routers",
            address=address,
            takes_sign_ins=takes,
            message_page_list="suspended",
            gives_no_ipv6=True,
            message_page_checked_at=read,
            message_page_missing=missing,
        )
    )
    db.flush()


def _decide(db, tenant, company="refuse"):
    return message_page.decide(
        db,
        tenant_id=tenant,
        login_id="login-1",
        company=company,
        routers=lambda: message_page.router_why(
            db,
            tenant,
            listed="suspended",
            connections={"radius"},
            valid=DAY,
            since=NOW - DAY,
            now=NOW,
        ),
    )


def test_refused_without_a_rule_or_setting(db):
    assert _decide(db, uuid4()) == ("refuse", "the company setting")


def test_the_narrowest_rule_wins(db, monkeypatch):
    tenant = uuid4()
    _router(db, tenant, "router-1", "192.0.2.1")
    facts = {"service": "login-1", "place": "place-1", "plan": "plan-1"}
    monkeypatch.setattr(
        message_page, "_facts", stand_in(message_page._facts, lambda *a: facts)
    )
    _rule(db, tenant, "plan", "plan-1", True)
    assert _decide(db, tenant)[0] == "message_page"
    _rule(db, tenant, "place", "place-1", False)
    assert _decide(db, tenant)[0] == "refuse"
    _rule(db, tenant, "service", "login-1", True)
    assert _decide(db, tenant) == ("message_page", "service rule: made up")


def test_a_refusal_that_cannot_be_checked_is_not_passed_over(db):
    tenant = uuid4()
    _router(db, tenant, "router-1", "192.0.2.1")
    _rule(db, tenant, "plan", "plan-1", False)
    assert _decide(db, tenant, company="message_page")[0] == "refuse"


@pytest.mark.parametrize(
    ("missing", "read", "form"),
    [
        (None, NOW, "message_page"),
        ("no redirect to the message page", NOW, "refuse"),
        (None, NOW - timedelta(days=2), "refuse"),
        (None, None, "refuse"),
    ],
)
def test_only_a_ready_router_gets_the_message_page(db, missing, read, form):
    tenant = uuid4()
    _router(db, tenant, "router-1", "192.0.2.1", missing, read)
    assert _decide(db, tenant, company="message_page")[0] == form


def test_one_router_that_is_not_ready_refuses_everybody(db):
    tenant = uuid4()
    _router(db, tenant, "router-1", "192.0.2.1")
    _router(db, tenant, "router-2", "192.0.2.2", read=None)
    assert _decide(db, tenant, company="message_page")[0] == "refuse"


def test_a_router_nobody_spoke_for_counts(db):
    tenant = uuid4()
    _router(db, tenant, "router-1", "192.0.2.1")
    _router(db, tenant, "router-2", "192.0.2.2", read=None)
    assert _decide(db, tenant, company="message_page")[0] == "refuse"


def test_a_session_where_none_should_be_refuses_by_name(db, seen):
    tenant = uuid4()
    _router(db, tenant, "router-1", "192.0.2.1")
    _router(db, tenant, "router-2", "192.0.2.2", read=None, takes=SignIns.NO)
    assert _decide(db, tenant, company="message_page")[0] == "message_page"
    seen.add("192.0.2.2")
    form, why = _decide(db, tenant, company="message_page")
    assert form == "refuse" and why.startswith("router-2 is said to take no")


@pytest.mark.parametrize("found", [None, (set(), {"198.51.100.7"})])
def test_nobody_to_ask_or_a_server_not_ours_refuses(db, monkeypatch, found):
    tenant = uuid4()
    _router(db, tenant, "router-1", "192.0.2.1")
    monkeypatch.setattr(
        message_page,
        "seen_servers",
        stand_in(message_page.seen_servers, lambda *a: found),
    )
    assert _decide(db, tenant, company="message_page")[0] == "refuse"


@pytest.mark.parametrize(
    ("listed", "ipv6", "why"),
    [
        ("another", True, "router-1 has not been read lately"),
        ("suspended", False, "router-1: nobody has said it gives no IPv6"),
    ],
)
def test_another_list_name_or_unsaid_ipv6_is_not_ready(db, listed, ipv6, why):
    tenant = uuid4()
    _router(db, tenant, "router-1", "192.0.2.1")
    db.query(DeviceAccess).update({"gives_no_ipv6": ipv6})
    said = message_page.router_why(
        db,
        tenant,
        listed=listed,
        connections={"radius"},
        valid=DAY,
        since=NOW - DAY,
        now=NOW,
    )
    assert said == why


def _row(**fields):
    return {"fields": {k.replace("_", "-"): v for k, v in fields.items()}}


_NAT = [_row(chain="dstnat", action="dst-nat", src_address_list="suspended")]
_JUMP = _row(
    chain="forward", action="jump", jump_target="wg", src_address_list="suspended"
)


@pytest.mark.parametrize(
    ("nat", "filters", "ready"),
    [
        (_NAT, [_JUMP, _row(chain="wg", action="drop")], True),
        (
            _NAT,
            [_row(chain="forward", action="drop", src_address_list="suspended")],
            True,
        ),
        (_NAT, [_JUMP, _row(chain="wg", action="drop", protocol="tcp")], False),
        (_NAT, [_JUMP, _row(chain="wg", action="drop", disabled="true")], False),
        (_NAT, [], False),
        ([], [_JUMP, _row(chain="wg", action="drop")], False),
        # a jump with its own condition, a rule above that accepts, a condition
        # the reading left out, and an open accept inside the chain
        (
            _NAT,
            [
                {"fields": dict(_JUMP["fields"], protocol="tcp")},
                _row(chain="wg", action="drop"),
            ],
            False,
        ),
        (
            _NAT,
            [
                _row(chain="forward", action="accept"),
                _JUMP,
                _row(chain="wg", action="drop"),
            ],
            False,
        ),
        (
            _NAT,
            [
                _row(
                    chain="forward",
                    action="accept",
                    connection_state="established,related",
                ),
                _JUMP,
                _row(chain="wg", action="drop"),
            ],
            False,
        ),
        (
            _NAT,
            [_JUMP, {**_row(chain="wg", action="drop"), "left_out": ["time"]}],
            False,
        ),
        (
            _NAT,
            [
                _JUMP,
                _row(chain="wg", action="accept", protocol="tcp"),
                _row(chain="wg", action="drop"),
            ],
            False,
        ),
    ],
)
def test_ready_means_redirected_and_held_back(nat, filters, ready):
    assert (message_page.judge(nat, filters, "suspended") == "") is ready


def test_the_page_goes_with_the_checked_list_a_speed_and_no_ipv6():
    wanted = {
        "attributes": {
            "rate_limit": "10000k/10000k",
            "delegated_ipv6_prefix": "2001:db8::/56",
            "framed_ipv4_address": "192.0.2.10",
        }
    }
    page = {"address_list": "unpaid", "rate_limit": "512k/512k"}
    sent = {a["key"]: a["value"] for a in _page_attributes(wanted, page)}
    assert sent == {"framed_ipv4_address": "192.0.2.10", **page}
