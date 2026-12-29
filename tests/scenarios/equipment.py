"""A stand-in for the equipment: the sign-in server and the devices answer as
told. Nothing is contacted.

``says`` is how the far side answers: "as told", "no answer", "not confirmed"
(it says done and holds what it held) or "refuses". Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from dotmac_kernel.lists import ListContext
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.commands import tenant_session
from dotmac_network_control import connections, desired, settings, tasks
from dotmac_pon_access.contracts import (
    AdmitOnt,
    AssignOnt,
    OntState,
    RegisterOlt,
    RegisterPonPort,
)
from dotmac_pon_access.models import Ont
from dotmac_pon_access.service import (
    admit_ont,
    assign_ont,
    register_olt,
    register_pon_port,
)

from tests.scenarios.journey import Held, act, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import NETWORK, SETUP

#: Turning sending on. Held by nobody at the start, so the walk gives it.
SENDS = frozenset({"network_control.sending.read", "network_control.sending.change"})


class StandIn:
    def __init__(self) -> None:
        self.says = "as told"
        #: (connection, operation, input) of every change handed over
        self.sent: list[tuple[str, str, dict[str, Any]]] = []
        #: what a customer device holds: path to value
        self.values: dict[str, Any] = {}
        self._ended: dict[str, str] = {}

    def read(self, open_session, tenant_id, connection, capability_id, payload):  # type: ignore[no-untyped-def]
        if self.says == "no answer":
            raise LookupError("no_answer")
        return {
            "values": {
                path: {"value": self.values[path], "type": "xsd:string"}
                for path in payload.get("paths", ())
                if path in self.values
            },
            "missing": [],
            "hidden": [],
            "read_from": "device",
        }

    def send(  # type: ignore[no-untyped-def]
        self,
        db,
        tenant_id,
        connection,
        capability_id,
        operation,
        step_input,
        command_id,
        secrets=None,
    ):
        ref = str(uuid4())
        self.sent.append((connection, operation, dict(step_input)))
        self._ended[ref] = {
            "no answer": "unknown",
            "refuses": "refused",
        }.get(self.says, "done")
        if self.says == "as told":
            for path, spec in (step_input.get("set") or {}).items():
                self.values[path] = spec["value"]
        return ref

    def outcome(self, db, tenant_id, operation_ref):  # type: ignore[no-untyped-def]
        return self._ended.get(operation_ref, "not_sent")

    def why(self, db, tenant_id, operation_ref):  # type: ignore[no-untyped-def]
        return ""

    def withdraw(self, db, tenant_id, operation_ref):  # type: ignore[no-untyped-def]
        self._ended[operation_ref] = "not_sent"

    def logins(self, username: str) -> list[dict[str, Any]]:
        """What was sent for one login, in order."""
        return [body for _, _, body in self.sent if body.get("username") == username]


def on(body: dict[str, Any]) -> bool:
    """Whether what was sent lets the customer browse."""
    return body["desired_state"] == "enabled" and body["policy_code"] == "active"


def run(cast: Cast, far: StandIn, later: timedelta = timedelta(0)) -> None:
    """The device job, twice: once to send and once to hear how it ended."""
    for _ in range(2):
        desired.run_devices(
            lambda: tenant_session(cast.engine, cast.organisation),
            far,
            cast.organisation,
            datetime.now(UTC) + later,
        )


class _Listed:
    """Stand-in for the integrator's list of connections: the ones named here are
    set up. Nothing else is asked of it."""

    def __init__(self, names: tuple[str, ...]) -> None:
        self.names = names

    def device_connections(self, db, tenant_id, capability_ids):  # type: ignore[no-untyped-def]
        return list(self.names)

    def device_connection_ids(self, db, tenant_id, capability_ids):  # type: ignore[no-untyped-def]
        return {name: connection_id(name) for name in self.names}


def connection_id(name: str) -> UUID:
    return uuid5(NAMESPACE_URL, f"walk-connection:{name}")


@contextmanager
def listed(*names: str) -> Iterator[None]:
    """These connections are set up, for as long as the step lasts."""
    before = tasks.carrier()
    tasks.install_carrier(_Listed(names))  # type: ignore[arg-type]
    try:
        yield
    finally:
        if before is None:
            tasks._CARRIER.clear()
        else:
            tasks.install_carrier(before)


def sending_row(
    ctx: ListContext, held: Held, key: str, name: str, connection: str
) -> None:
    """A connection that is set up is put on "what may be sent": New, and the
    connection chosen from the list."""
    # a connection the installation really has keeps its own id
    real = connection in connections.set_up(ctx.db, ctx.tenant_id)
    with nullcontext() if real else listed(connection):
        make(
            ctx,
            held,
            key,
            name,
            "sending",
            given={"chosen": connection},
        )


def sends_to(cast: Cast, held: Held, key: str, connection: str) -> None:
    """Logins go to ``connection``; a person turns sending to it on."""
    with cast.staff("setup", SETUP) as ctx:
        upsert_by_key(
            ctx.db,
            settings.NETWORK_DOMAIN,
            settings.LOGIN_CONNECTION.key,
            connection,
            tenant_id=ctx.tenant_id,
        )
    name = f"sending:{connection}"
    with cast.staff("sending", SENDS) as ctx:
        sending_row(ctx, held, f"{key}:{name}", name, connection)
    for step, values in (
        ("send_all", {}),
        ("only_writer", {}),
        ("allow_unpaid", {"number": "0"}),
    ):
        with cast.staff("sending", SENDS) as ctx:
            act(
                ctx,
                held,
                f"{key}:{name}:{step}",
                name,
                "sending",
                step,
                values=values,
            )


def login_for(cast: Cast, held: Held, key: str, service: object) -> str:
    """The service's login; its name."""
    username = f"walk-{held.run[:8]}"
    with cast.staff("network", NETWORK) as ctx:
        make(
            ctx,
            held,
            f"{key}:login",
            "login",
            "access_login",
            given={"service_ref": str(service), "username": username},
        )
    return username


def olt_with_ont(cast: Cast, held: Held, code: str, *serials: str) -> None:
    """An OLT, one port and these devices seen on it. ``held.ids`` keeps the port
    as "port" and each device under its serial number."""
    with cast.staff("network", NETWORK) as ctx:
        olt = register_olt(
            ctx.db,
            tenant_id=ctx.tenant_id,
            command=RegisterOlt(
                code, code, f"mgmt:{code}", "huawei", ("ont.register",)
            ),
        )
        port = register_pon_port(
            ctx.db,
            tenant_id=ctx.tenant_id,
            command=RegisterPonPort(olt.id, 1, 1, "0/1/1", 32),
        )
        held.ids["port"] = str(port.id)
        for serial in serials:
            ont = admit_ont(
                ctx.db,
                tenant_id=ctx.tenant_id,
                command=AdmitOnt(serial, "huawei", port.id, f"seen:{serial}", ctx.now),
            )
            held.ids[serial] = str(ont.id)


def assign(cast: Cast, held: Held, serial: str, service: object) -> None:
    with cast.staff("network", NETWORK) as ctx:
        row = ctx.db.get(Ont, UUID(held.ids[serial]))
        assign_ont(
            ctx.db,
            tenant_id=ctx.tenant_id,
            command=AssignOnt(
                row.id,
                OntState(row.state),
                str(service),
                f"walk:{serial}",
                ctx.now,
            ),
        )
