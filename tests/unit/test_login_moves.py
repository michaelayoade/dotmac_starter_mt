"""Moving a login: written to the new sign-in server, confirmed there, then
refused on the old one; a stop goes to both until the old has confirmed."""

from __future__ import annotations

import json
from uuid import uuid4

import pytest
from dotmac_kernel.audit_record import _steps_by_action
from dotmac_network_control import desired, sending
from dotmac_network_control.models import (
    ChangeStatus,
    DeviceAccess,
    DeviceChange,
    DeviceSection,
)
from sqlalchemy import select

from tests.unit.test_device_changes import NOW, db, held

__all__ = ["db", "held"]


def routers(db, tenant, **lists):
    for connection, addresses in lists.items():
        policy = sending.policy_made(db, tenant, connection)
        policy.clients = json.dumps(addresses)
        policy.clients_read_at = NOW
    db.flush()


def want(db, tenant, login, on=True):
    desired.want_login(
        db,
        tenant_id=tenant,
        login_id=login,
        username="made-up",
        secret_version=1,
        on=on,
        service_kind="login",
        decision_ref="decision-1",
        actor_ref="p",
        now=NOW,
    )


def both(db, login):
    out = []
    for ref in (f"login:{login}", f"former_login:{login}"):
        access = db.scalar(select(DeviceAccess).where(DeviceAccess.device_ref == ref))
        part = db.scalar(
            select(DeviceSection).where(DeviceSection.access_id == access.id)
        )
        out.append((access, part))
    return out


def accept(part):
    wanted = json.loads(part.wanted)
    part.applied = json.dumps(
        {
            k: wanted[k]
            for k in ("username", "secret_version", "on", "off_as")
            if k in wanted
        }
    )


def moved(db, held):
    tenant, login = uuid4(), uuid4()
    routers(db, tenant, old=["192.0.2.1"], new=["192.0.2.1"])
    held["login_connection"] = "old"
    want(db, tenant, login)
    access = db.scalar(
        select(DeviceAccess).where(DeviceAccess.device_ref == f"login:{login}")
    )
    part = db.scalar(select(DeviceSection).where(DeviceSection.access_id == access.id))
    access.adopted_at = NOW
    accept(part)
    held["login_connection"] = "new"
    # changing the setting alone moves nobody
    want(db, tenant, login)
    assert access.connection == "old"
    assert desired.move_logins(db, tenant, NOW) == 1
    return tenant, login


def test_the_old_server_keeps_the_login_until_the_new_one_confirms(db, held):
    tenant, login = moved(db, held)
    (new, part), (old, kept) = both(db, login)
    assert (new.connection, new.moved_from, old.connection) == ("new", "old", "old")
    assert part.applied is None
    assert json.loads(kept.wanted)["on"] is True
    accept(part)
    desired._moved_on(db, new, NOW)
    assert json.loads(kept.wanted)["on"] is False
    assert new.moved_from == "old"  # not finished: the old has not confirmed
    accept(kept)
    desired._moved_on(db, old, NOW)
    assert new.moved_from is None


def test_a_stop_goes_to_both_servers(db, held):
    tenant, login = moved(db, held)
    want(db, tenant, login, on=False)
    (_, part), (_, kept) = both(db, login)
    assert json.loads(part.wanted)["on"] is False
    assert json.loads(kept.wanted)["on"] is False


def test_nothing_moves_twice_while_unfinished(db, held):
    tenant, login = moved(db, held)
    held["login_connection"] = "third"
    assert desired.move_logins(db, tenant, NOW) == 0


def test_the_old_server_is_not_refused_while_a_router_is_missing(db, held):
    tenant, login = moved(db, held)
    routers(db, tenant, new=["192.0.2.9"])
    (new, part), (_, kept) = both(db, login)
    accept(part)
    desired.move_on(db, tenant, NOW)
    assert json.loads(kept.wanted)["on"] is True
    assert "moved" not in json.loads(kept.wanted), "a copy counts as harm"
    routers(db, tenant, new=["192.0.2.1"])
    desired.move_on(db, tenant, NOW)
    assert json.loads(kept.wanted)["moved"] is True
    assert new.moved_from == "old"


def test_one_off_when_moved_who_then_pays_keeps_both_servers_in_reach(db, held):
    tenant, login = uuid4(), uuid4()
    routers(db, tenant, old=["192.0.2.1"], new=["192.0.2.9"])
    held["login_connection"] = "old"
    want(db, tenant, login, on=False)
    access = db.scalar(
        select(DeviceAccess).where(DeviceAccess.device_ref == f"login:{login}")
    )
    part = db.scalar(select(DeviceSection).where(DeviceSection.access_id == access.id))
    access.adopted_at = NOW
    accept(part)
    held["login_connection"] = "new"
    desired.move_logins(db, tenant, NOW)
    want(db, tenant, login)
    (new, part), (_, kept) = both(db, login)
    accept(part)
    desired.move_on(db, tenant, NOW)
    assert new.moved_from == "old", "an earlier refusal ended the move"
    want(db, tenant, login, on=False)
    (_, _), (_, kept) = both(db, login)
    assert json.loads(kept.wanted)["on"] is False


def test_a_new_empty_server_is_sent_everything_again(db, held):
    tenant, login = moved(db, held)
    (new, part), _ = both(db, login)
    accept(part)
    assert desired.send_again(db, tenant, "new", None) == 1
    assert part.applied is None and part.look_asked


def test_a_server_said_to_be_gone_is_no_longer_waited_for(db, held):
    tenant, login = moved(db, held)
    assert desired.server_gone(db, tenant, "old", None) == 1
    (new, _), (_, kept) = both(db, login)
    assert new.moved_from is None and new.connection == "new"
    assert kept.wanted == "" and kept.applied is None


def test_the_server_of_new_logins_is_never_the_gone_one(db, held):
    tenant, _ = moved(db, held)
    with pytest.raises(desired.DeviceError):
        desired.server_gone(db, tenant, "new", None)


def change_of(db, access, state):
    part = db.scalar(select(DeviceSection).where(DeviceSection.access_id == access.id))
    change = DeviceChange(
        id=uuid4(),
        tenant_id=access.tenant_id,
        access_id=access.id,
        section_id=part.id,
        title="login",
        state=state,
        steps="{}",
        before_at=NOW,
        requested_by="automatic",
    )
    with _steps_by_action([], [DeviceChange.__table__]):  # born as it stood
        db.add(change)
        db.flush()
    return change


@pytest.mark.parametrize("state", [ChangeStatus.APPROVED, ChangeStatus.WAITING])
def test_a_change_open_when_its_server_is_replaced_ends_as_not_sent(db, held, state):
    tenant, login = moved(db, held)
    (new, _), _ = both(db, login)
    change = change_of(db, new, state)
    assert desired.send_again(db, tenant, "new", None) == 1
    assert change.state is ChangeStatus.NOT_SENT


def test_one_already_off_is_still_known_as_off(db, held):
    tenant, login = moved(db, held)
    (_, part), _ = both(db, login)
    part.applied = json.dumps({"on": False, "off_as": "refuse", "username": "u"})
    desired.send_again(db, tenant, "new", None)
    assert json.loads(part.applied) == {"on": False, "off_as": "refuse"}


def test_going_back_refuses_nobody(db, held):
    tenant, login = moved(db, held)
    held["login_connection"] = "old"
    assert desired.server_gone(db, tenant, "new", None) == 1
    (new, _), (_, kept) = both(db, login)
    assert (new.connection, new.moved_from, kept.wanted) == ("old", None, "")
