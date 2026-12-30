"""The network manager replaces the sign-in server: every login is moved to
another connection by one action, stopped before its first group and gone on,
and the old server is told to refuse only after the new one holds the login.

Stand-in, for the two sign-in servers only: each lists the same router
(192.0.2.1) as one it accepts, says "done" to what it is handed and holds what
it was told. It assumes a real server answers both. Each connection is taken as
set up: the integrator's list of connections is stood in. The setting that
switches moving on is saved beside the page that declares it. Written new, not
run.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from uuid import UUID

import pytest
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from dotmac_network_control import settings
from dotmac_network_control.models import DeviceAccess, LoginMove
from sqlalchemy import select

from tests.scenarios.equipment import StandIn, listed, login_for, on, run, sending_row
from tests.scenarios.journey import Held, act
from tests.scenarios.people import Cast
from tests.scenarios.running import paying_customer

_MANAGER = ("network manager", "network_manager")


class _SignInServers(StandIn):
    def read(self, open_session, tenant_id, connection, capability_id, payload):  # type: ignore[no-untyped-def]
        if capability_id == "network.sign_in_clients.read.v1":
            return {"clients": ["192.0.2.1"]}
        return super().read(open_session, tenant_id, connection, capability_id, payload)


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _saved(cast: Cast, spec: Any, value: object) -> None:
    with cast.acting(*_MANAGER) as ctx:
        upsert_by_key(ctx.db, spec.domain, spec.key, value, tenant_id=ctx.tenant_id)


def _press(
    cast: Cast,
    held: Held,
    step: str,
    name: str,
    code: str,
    action: str,
    **values: str,
) -> None:
    with cast.acting(*_MANAGER) as ctx:
        act(
            ctx,
            held,
            f"walk:{held.run}:{step}",
            name,
            code,
            action,
            values=values or None,
        )


def _sends(cast: Cast, held: Held, connection: str) -> None:
    """The connection is put on "What may be sent" and sending is turned on."""
    name = f"sending:{connection}"
    with cast.acting(*_MANAGER) as ctx:
        sending_row(ctx, held, f"walk:{held.run}:{name}", name, connection)
    for action, values in (
        ("send_all", {}),
        ("only_writer", {}),
        ("allow_unpaid", {"number": "0"}),
    ):
        _press(cast, held, f"{name}:{action}", name, "sending", action, **values)


def _new_logins(cast: Cast, held: Held, connection: str, step: str = "new") -> None:
    """Chosen on the connection's row. ``step``: a press of its own."""
    name = f"sending:{connection}"
    with (
        listed(connection),
        cast.acting(*_MANAGER) as ctx,
    ):
        act(ctx, held, f"walk:{held.run}:{name}:{step}", name, "sending", "new_logins")


def _where(cast: Cast, held: Held) -> tuple[str, str]:
    """``(the move's status, the server the login is on)``."""
    with cast.acting(*_MANAGER) as ctx:
        move = ctx.db.get(LoginMove, UUID(held.ids["move"]))
        login = ctx.db.scalars(
            select(DeviceAccess).where(
                DeviceAccess.device_ref == f"login:{held.ids['login']}"
            )
        ).one()
        return str(move.state), login.connection


@pytest.mark.journey("J78")
def test_every_login_is_moved_to_another_server(cast: Cast) -> None:
    held = Held()
    far = _SignInServers()
    old, new = (f"{name}-{held.run[:6]}" for name in ("old", "new"))
    service = paying_customer(cast, held, f"walk:{held.run}")
    _sends(cast, held, old)
    _new_logins(cast, held, old)
    cast.run_job("services", "run_services")
    name = login_for(cast, held, f"walk:{held.run}", service)
    run(cast, far)
    assert [c for c, _, body in far.sent if body.get("username") == name] == [old]

    # the new server: chosen for logins, and its routers read
    _sends(cast, held, new)
    _new_logins(cast, held, new)
    _saved(cast, settings.LOGIN_MOVES_ON, True)
    run(cast, far)
    assert not [c for c, _, _ in far.sent if c == new], "moved by a setting alone"

    _press(cast, held, "move", f"sending:{new}", "sending", "move_all")
    # the server of new logins stays while the move is under way
    with pytest.raises(ActionRefused, match=r"refused\.move_under_way"):
        _new_logins(cast, held, old, step="again")
    with cast.acting(*_MANAGER) as ctx:
        held.ids["move"] = str(
            ctx.db.scalars(
                select(LoginMove.id).where(LoginMove.to_connection == new)
            ).one()
        )
    _press(cast, held, "stop", "move", "login_move", "stop_move")
    run(cast, far)
    assert _where(cast, held) == ("stopped", old), "a stopped move took a login"

    _press(cast, held, "go-on", "move", "login_move", "resume_move")
    for _ in range(4):
        run(cast, far)
    assert _where(cast, held) == ("done", new)

    said = [(c, on(body)) for c, _, body in far.sent if body.get("username") == name]
    assert (new, True) in said, "the new server was never told to let it in"
    assert said[-1] == (old, False), "the old server still lets it in"
    assert said.index((new, True)) < said.index((old, False))
