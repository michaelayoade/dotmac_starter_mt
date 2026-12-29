"""The presses of a network person, by the road the page's buttons take: moving
every login, taking a first call-in, a device's custody, and retiring a device.

What a press can't make (a login on an old server, a device that called in, a
service that ended) is set up directly; every step a person takes is pressed.
Nothing is sent to equipment. Written new, not run.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from dotmac_kernel.list_action import ActionError
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.commands import planted, tenant_session
from dotmac_kernel.testing.kind_conformance import World
from dotmac_network_control import desired, sending, settings, tasks
from dotmac_network_control.models import (
    AcsCallIn,
    Custody,
    DeviceAccess,
    DeviceCustodyEvent,
    LoginMove,
)
from dotmac_pon_access.models import Ont
from sqlalchemy import select

from tests.scenarios.equipment import StandIn, listed, run, sends_to
from tests.scenarios.journey import Held, act, kind, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import FRONT
from tests.scenarios.selling import _customer

MOVER = frozenset(
    {
        "network_control.sending.read",
        "network_control.sending.change",
        "network_control.login_move.read",
        "network_control.call_in.read",
        "network_control.device_change.approve",
    }
)
TAKER = frozenset(
    {
        "network_control.call_in.read",
        "network_control.custody_event.read",
        "network_control.device_access.read",
        "network_control.device_access.change",
        "network_control.device_access.clear",
        "customers.read",
    }
)
HANDS_OUT = frozenset(
    {
        "pon_access.customer_device.read",
        "pon_access.customer_device.change",
        "pon_access.customer_device.hand_over",
    }
)


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _set(cast: Cast, spec: object, value: object) -> None:
    with tenant_session(cast.engine, cast.organisation) as db:
        upsert_by_key(
            db,
            spec.domain,  # type: ignore[attr-defined]
            spec.key,  # type: ignore[attr-defined]
            value,
            tenant_id=cast.organisation,
        )


def _routers_known(cast: Cast, *connections: str) -> None:
    with tenant_session(cast.engine, cast.organisation) as db:
        for name in connections:
            policy = sending.policy_made(db, cast.organisation, name)
            policy.clients = json.dumps(["192.0.2.1"])
            policy.clients_read_at = datetime.now(UTC)


def _press(cast: Cast, held: Held, name: str, code: str, action: str) -> None:
    rights = MOVER if code in ("sending", "login_move") else TAKER
    with cast.staff("network mover", rights) as ctx:
        act(ctx, held, f"{held.run}:{uuid4().hex}", name, code, action)


def _where(cast: Cast, held: Held, name: str) -> tuple[str, str]:
    """``(the move's status, the server the login is on)``."""
    with cast.staff("network mover", MOVER) as ctx:
        move = ctx.db.get(LoginMove, UUID(held.ids[name]))
        login = ctx.db.get(DeviceAccess, UUID(held.ids["login"]))
        return str(move.state), login.connection


def _newest_move(cast: Cast, held: Held, name: str, to: str) -> None:
    with cast.staff("network mover", MOVER) as ctx:
        held.ids[name] = str(
            ctx.db.scalars(
                select(LoginMove.id).where(
                    LoginMove.tenant_id == ctx.tenant_id,
                    LoginMove.to_connection == to,
                )
            ).one()
        )


def test_every_login_moved_stopped_gone_on_and_turned_back(cast: Cast) -> None:
    held = Held()
    far = StandIn()
    old, new, third = (f"{name}-{held.run[:6]}" for name in ("old", "new", "third"))
    sends_to(cast, held, held.run, old)
    with tenant_session(cast.engine, cast.organisation) as db:
        login = DeviceAccess(
            tenant_id=cast.organisation,
            device_ref=f"login:{uuid4()}",
            device_type=sending.SIGN_IN,
            connection=old,
        )
        db.add(login)
        db.flush()
        held.ids["login"] = str(login.id)
    sends_to(cast, held, held.run, new)
    _routers_known(cast, old, new, third)
    _set(cast, settings.LOGIN_MOVES_ON, True)

    _press(cast, held, f"sending:{new}", "sending", "move_all")
    _newest_move(cast, held, "first", new)
    _press(cast, held, "first", "login_move", "stop_move")
    run(cast, far)
    assert _where(cast, held, "first") == ("stopped", old)

    _press(cast, held, "first", "login_move", "resume_move")
    run(cast, far)
    assert _where(cast, held, "first") == ("done", new)

    _press(cast, held, "first", "login_move", "turn_back")
    _press(cast, held, "first", "login_move", "stop_return")
    run(cast, far)
    assert _where(cast, held, "first") == ("return_stopped", new)

    # Go on keeps turning back: it does not move everybody forward again
    _press(cast, held, "first", "login_move", "resume_return")
    assert _where(cast, held, "first")[0] == "turning_back"
    run(cast, far)
    assert _where(cast, held, "first") == ("turned_back", old)


def test_no_turn_back_beside_another_move(cast: Cast) -> None:
    held = Held()
    far = StandIn()
    old, new, third = (f"{name}-{held.run[:6]}" for name in ("old", "new", "third"))
    sends_to(cast, held, held.run, old)
    with tenant_session(cast.engine, cast.organisation) as db:
        login = DeviceAccess(
            tenant_id=cast.organisation,
            device_ref=f"login:{uuid4()}",
            device_type=sending.SIGN_IN,
            connection=old,
        )
        db.add(login)
        db.flush()
        held.ids["login"] = str(login.id)
    sends_to(cast, held, held.run, new)
    _routers_known(cast, old, new, third)
    _set(cast, settings.LOGIN_MOVES_ON, True)
    _press(cast, held, f"sending:{new}", "sending", "move_all")
    _newest_move(cast, held, "first", new)
    run(cast, far)

    sends_to(cast, held, held.run, third)
    _routers_known(cast, old, new, third)
    _press(cast, held, f"sending:{third}", "sending", "move_all")
    with pytest.raises(ActionError):
        _press(cast, held, "first", "login_move", "turn_back")
    assert _where(cast, held, "first") == ("done", new)


class _Server:
    """A management server that tells of devices which registered."""

    def __init__(self, *serials: str) -> None:
        self.serials = serials

    def read(self, *args: object) -> dict[str, object]:
        return {
            "devices": [
                {
                    "device": f"server-{number}",
                    "serial_number": serial,
                    "registered": datetime.now(UTC).isoformat(),
                }
                for number, serial in enumerate(self.serials)
            ]
        }


def _calls_in(cast: Cast, held: Held, *serials: str) -> None:
    with listed("management"):
        _set(cast, settings.CALL_IN_CONNECTION, "management")
    with planted(tasks, "carrier", lambda: _Server(*serials)):
        cast.run_job("network_control", "read_call_ins")
    with cast.staff("network taker", TAKER) as ctx:
        rows = ctx.db.scalars(
            select(AcsCallIn).where(AcsCallIn.tenant_id == ctx.tenant_id)
        )
        held.ids.update({row.remote_ref: str(row.id) for row in rows})


def _recorded_for_a_customer(cast: Cast, held: Held, serial: str) -> None:
    with cast.staff("office", FRONT) as ctx:
        _customer(ctx, held, f"{held.run}:customer")
    with tenant_session(cast.engine, cast.organisation) as db:
        access = desired._unreached(db, cast.organisation, serial)
        access.account_id = UUID(held.ids["customer"])
        db.flush()
        held.ids["device"] = str(access.id)


def test_take_in_names_the_customer_in_the_list_and_the_question(cast: Cast) -> None:
    held = Held()
    serial = f"MADE{held.run[:8]}".upper()
    name = f"Made-up Customer {held.run[:8]}"
    _recorded_for_a_customer(cast, held, serial)
    _calls_in(cast, held, serial)
    call = held.ids["server-0"]
    with cast.staff("network taker", TAKER) as ctx:
        row = kind("call_in").reader.records(ctx, [call])[call]
        assert (row["recorded_device"], row["recorded_customer"]) == (serial, name)
        offered = kind("call_in").kind.declared.spec
        question = next(one for one in offered.actions if one.code == "take_in")
        assert question.held is not None
        assert name in [said for _, said in question.held(ctx, call)]
    # without the right to see customers: that there is one, and which device
    with cast.staff("taker only", TAKER - {"customers.read"}) as ctx:
        row = kind("call_in").reader.records(ctx, [call])[call]
        assert row["recorded_customer"] == "A customer you may not see"
        offered = kind("call_in").kind.declared.spec
        question = next(one for one in offered.actions if one.code == "take_in")
        assert question.held is not None
        shown = [said for _, said in question.held(ctx, call)]
        assert shown == [serial, "A customer you may not see"]
    held.ids["call"] = call
    _press(cast, held, "call", "call_in", "take_in")
    with cast.staff("network taker", TAKER) as ctx:
        access = ctx.db.get(DeviceAccess, UUID(held.ids["device"]))
        assert access.remote_ref == "server-0"


def test_two_devices_saying_one_serial_are_taken_in_by_nobody(cast: Cast) -> None:
    held = Held()
    serial = f"MADE{held.run[:8]}".upper()
    _recorded_for_a_customer(cast, held, serial)
    _calls_in(cast, held, serial, serial.lower())
    for name in ("server-0", "server-1"):
        with pytest.raises(ActionError):
            _press(cast, held, name, "call_in", "take_in")
    with cast.staff("network taker", TAKER) as ctx:
        access = ctx.db.get(DeviceAccess, UUID(held.ids["device"]))
        assert access.remote_ref is None


def test_received_and_cleared_each_leave_a_line_in_words(cast: Cast) -> None:
    held = Held()
    far = StandIn()
    serial = f"MADE{held.run[:8]}".upper()
    with tenant_session(cast.engine, cast.organisation) as db:
        # the service it was on ended
        desired.release(
            db,
            None,
            tenant_id=cast.organisation,
            device_ref=serial,
            holder=str(uuid4()),
            now=datetime.now(UTC),
        )
        held.ids["device"] = str(desired.access_id_of(db, cast.organisation, serial))

    def custody() -> Custody:
        with cast.staff("network taker", TAKER) as ctx:
            return ctx.db.get(DeviceAccess, UUID(held.ids["device"])).custody

    _press(cast, held, "device", "device_access", "received")
    assert custody() is Custody.CLEARING
    run(cast, far)
    assert custody() is Custody.TO_LOOK_AT
    with cast.staff("network taker", TAKER) as ctx:
        act(
            ctx,
            held,
            f"{held.run}:cleared",
            "device",
            "device_access",
            "cleared",
            values={"why": "Held the button until it blinked"},
        )
    run(cast, far)
    assert custody() is Custody.OK

    with cast.staff("network taker", TAKER) as ctx:
        ids = [
            str(one)
            for one in ctx.db.scalars(
                select(DeviceCustodyEvent.id)
                .where(DeviceCustodyEvent.tenant_id == ctx.tenant_id)
                .order_by(DeviceCustodyEvent.at)
            )
        ]
        rows = kind("custody_event").reader.records(ctx, ids)
        why = [rows[one]["why"] for one in ids]
        assert why == [
            "Taken off a service",
            "Received back",
            "It has to be reset by hand",
            "Held the button until it blinked",
            "Cleared, with nothing left waiting for it",
        ]
        # a person's own press names them; the job says it did it by itself
        assert rows[ids[1]]["by_name"] != "The system, by itself"
        assert rows[ids[2]]["by_name"] == "The system, by itself"
    assert not far.sent


def test_retired_and_back_again_as_the_same_record(cast: Cast) -> None:
    held = Held()
    serial = f"MADE{held.run[:8]}".upper()
    given = {
        "device_kind": "router",
        "serial_number": serial,
        "vendor_family": "maker",
    }

    def admit(name: str) -> None:
        with cast.staff("hands out", HANDS_OUT) as ctx:
            make(
                ctx,
                held,
                f"{held.run}:{name}",
                name,
                "customer_device",
                given=given,
            )

    def retired_on() -> object:
        with cast.staff("hands out", HANDS_OUT) as ctx:
            return ctx.db.get(Ont, UUID(held.ids["router"])).retired_on

    admit("router")
    with cast.staff("hands out", HANDS_OUT) as ctx:
        act(
            ctx,
            held,
            f"{held.run}:retire",
            "router",
            "customer_device",
            "retire",
            values={"why": "Broken"},
        )
    assert retired_on() is not None
    admit("again")
    assert held.ids["again"] == held.ids["router"]
    assert retired_on() is None
