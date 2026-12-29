"""A peer is written the router's way, and its shared key is never in it."""

# ruff: noqa: F811  (the fixtures of the device changes are used by name)

from __future__ import annotations

import base64
from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.record_secrets import put_secret
from dotmac_network_control import definitions, desired, peers
from dotmac_network_control.models import (
    ChangeStatus,
    DeviceChange,
    DeviceSection,
    WireguardPeer,
)
from sqlalchemy import select

from tests.unit.test_device_changes import (  # noqa: F401
    NOW,
    Carrier,
    approve,
    db,
    held,
    nobody_holds_back,
    opener,
    router,
)

_KEY = base64.b64encode(bytes(32)).decode()


def test_a_peer_is_written_the_routers_way() -> None:
    said = peers.checked(
        {"name": "p1", "public_key": _KEY, "allowed_address": " 192.0.2.0/24 "}
    )
    assert said["allowed_address"] == "192.0.2.0/24"
    peer = SimpleNamespace(
        interface="wg0",
        public_key=_KEY,
        allowed_address="192.0.2.0/24",
        endpoint_address=None,
        endpoint_port=None,
        keepalive_seconds=25,
        preshared_key_secret_sealed="sealed",
    )
    assert peers.values_of(peer) == {
        "interface": "wg0",
        "public-key": _KEY,
        "allowed-address": "192.0.2.0/24",
        "persistent-keepalive": "25s",
    }


@pytest.mark.parametrize(
    "values",
    [
        {"name": "a:b"},
        {"public_key": "short"},
        {"allowed_address": "everywhere"},
        {"allowed_address": ""},
        {"endpoint_port": 70000},
        {"keepalive_seconds": -1},
    ],
)
def test_what_is_no_peer_is_refused(values) -> None:
    with pytest.raises(desired.DeviceError):
        peers.checked(values)


@pytest.mark.parametrize(
    ("row", "said"),
    [
        (None, {}),
        (
            SimpleNamespace(
                idle_timeout_seconds=600, simultaneous_use=None, server_group="home"
            ),
            {"idle_timeout_seconds": "600", "profile_group": "home"},
        ),
    ],
)
def test_a_kinds_profile_says_only_what_it_holds(row, said) -> None:
    held = SimpleNamespace(scalar=lambda *a: row)
    assert desired._limits_of(held, uuid4(), "internet") == said


def _peer_on(db):
    tenant = uuid4()
    router(db, tenant)
    access = db.scalar(select(DeviceSection.access_id))
    WireguardPeer.__table__.create(db.connection(), checkfirst=True)
    peer = WireguardPeer(
        id=uuid4(),
        tenant_id=tenant,
        access_id=access,
        name="p1",
        interface="wg0",
        public_key=_KEY,
        allowed_address="192.0.2.0/24",
    )
    db.add(peer)
    db.flush()
    peers.wish(
        db, tenant_id=tenant, peer_id=peer.id, on=True, actor_ref="person", now=NOW
    )
    return tenant, peer


def _part(db):
    return db.scalar(select(DeviceSection).where(DeviceSection.section.endswith(":p1")))


def _there(peer):
    """The router's answer while it holds the row."""
    row = {"key": "p1", "ours": True, "fields": peers.values_of(peer)}
    return {"rows": [row]}


_GONE = {"rows": []}


def _cleared(db):
    """A peer on its router whose shared key a person has just cleared, the
    router read since."""
    tenant, peer = _peer_on(db)
    peers.rekey(db, tenant_id=tenant, peer_id=peer.id, actor_ref="person", now=NOW)
    carrier = Carrier(_there(peer))
    assert desired.look(opener(db), carrier, tenant, _part(db).id, NOW)
    return tenant, peer, carrier


def _pair(db):
    first = db.scalar(
        select(DeviceChange).where(DeviceChange.after_change_id.is_(None))
    )
    second = db.scalar(
        select(DeviceChange).where(DeviceChange.after_change_id == first.id)
    )
    return first, second


def test_a_cleared_key_plans_both_changes_at_once_each_to_be_approved(db, held):
    assert held["automatic_repair"] is False  # planned also then
    tenant, peer, _ = _cleared(db)
    assert peers.wish_due(db, tenant, NOW) == 1
    first, second = _pair(db)
    assert (first.state, second.state) == (ChangeStatus.APPROVAL,) * 2
    assert "1 of 2" in first.title and "2 of 2" in second.title
    assert peer.state == "rekey"
    said = peers.still_there(db, SimpleNamespace(tenant_id=tenant), [peer.id], None)
    assert "line drops" in said[peer.id] and "approval" in said[peer.id]
    assert peers.wish_due(db, tenant, NOW) == 0  # nothing twice


def test_the_line_is_not_taken_down_before_the_return_is_approved(db, held):
    tenant, _, carrier = _cleared(db)
    peers.wish_due(db, tenant, NOW)
    first, second = _pair(db)
    approve(db, first.id)
    assert not desired.send(db, carrier, tenant_id=tenant, change_id=first.id)
    approve(db, second.id)
    # the return never goes before the removal is done
    assert not desired.send(db, carrier, tenant_id=tenant, change_id=second.id)
    assert carrier.sent == []


def test_off_and_back_is_said_as_down_until_seen_back(db, held):
    tenant, peer, carrier = _cleared(db)
    peers.wish_due(db, tenant, NOW)
    first, second = _pair(db)
    approve(db, first.id)
    approve(db, second.id)
    assert desired.send(db, carrier, tenant_id=tenant, change_id=first.id)
    carrier.answer = _GONE
    followed = desired.follow(opener(db), carrier, tenant, first.id, NOW)
    assert followed is ChangeStatus.DONE
    assert peer.state == "back"
    scope = SimpleNamespace(tenant_id=tenant)
    assert peers.still_there(db, scope, [peer.id], None)[peer.id].startswith(
        "line down"
    )
    later = NOW + timedelta(hours=1)
    assert peers.unconfirmed(db, tenant, later) == [
        "Line down, WireGuard peer off its router: device-1 p1"
    ]
    assert desired.send(db, carrier, tenant_id=tenant, change_id=second.id)
    assert [sent[1] for sent in carrier.sent] == ["row.remove", "row.ensure"]
    carrier.answer = _there(peer)
    followed = desired.follow(opener(db), carrier, tenant, second.id, NOW)
    assert followed is ChangeStatus.DONE
    peers.wish_due(db, tenant, NOW)
    assert (peer.state, peer.unsettled_since) == ("on", None)
    assert peers.unconfirmed(db, tenant, later) == []


@pytest.mark.parametrize("which", [0, 1])
def test_cancelling_either_half_before_the_removal_cancels_both(db, held, which):
    tenant, _, _ = _cleared(db)
    peers.wish_due(db, tenant, NOW)
    pair = _pair(db)
    desired.move_change(pair[which], ChangeStatus.CANCELLED)
    assert peers.wish_due(db, tenant, NOW) == 0
    assert {change.state for change in pair} == {ChangeStatus.CANCELLED}
    assert peers.unconfirmed(db, tenant, NOW + timedelta(hours=1)) == [
        "WireGuard peer still on its router as it was, to be replaced: device-1 p1"
    ]


def test_a_key_set_before_the_removal_is_written_in_place(db, held):
    tenant, peer, _ = _cleared(db)
    peers.wish_due(db, tenant, NOW)
    put_secret(peer, "preshared_key_secret_sealed", _KEY)
    peers.key_set(db, tenant_id=tenant, peer_id=peer.id, actor_ref="person", now=NOW)
    assert peer.state == "on"
    assert {change.state for change in _pair(db)} == {ChangeStatus.CANCELLED}


@pytest.mark.parametrize("state", ["on", "rekey", "back"])
def test_a_peer_on_or_coming_back_is_changed_only_with_the_devices_right(
    db, held, state
):
    tenant, peer = _peer_on(db)
    peer.state = state
    db.flush()
    ctx = SimpleNamespace(
        db=db, tenant_id=tenant, actor_id="other", now=NOW, can=lambda right: False
    )
    with pytest.raises(definitions.ConflictError):
        definitions._change_peer(ctx, peer.id, {"allowed_address": "192.0.2.0/25"})
    with pytest.raises(definitions.ActionRefused):
        definitions._peer_key_set(ctx, peer.id, "preshared_key_secret_sealed")


def test_a_read_that_never_came_back_is_asked_again_and_told(db, held):
    tenant, peer = _peer_on(db)
    peers.rekey(db, tenant_id=tenant, peer_id=peer.id, actor_ref="person", now=NOW)
    assert not desired.look(opener(db), Carrier(None), tenant, _part(db).id, NOW)
    assert _part(db).look_asked is False
    peers.wish_due(db, tenant, NOW)
    assert _part(db).look_asked is True
    assert peers.unconfirmed(db, tenant, NOW) == []  # not yet long enough
    assert len(peers.unconfirmed(db, tenant, NOW + timedelta(hours=1))) == 1


@pytest.mark.parametrize(
    "address",
    [
        "192.0.2.1",
        "198.18.0.1",
        "198.51.100.1",
        "203.0.113.1",
        "240.0.0.1",
        "255.255.255.255",
        "169.254.0.1",
        "127.0.0.1",
        "0.0.0.0",  # noqa: S104
    ],
)
def test_only_the_three_private_ranges_are_a_home(address) -> None:
    with pytest.raises(desired.DeviceError):
        desired._lan_address(address)


@pytest.mark.parametrize("address", ["10.0.0.1", "172.31.0.1", "192.168.1.1"])
def test_the_three_private_ranges_are_taken(address) -> None:
    assert desired._lan_address(address) == address
