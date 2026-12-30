"""An ACS behind a connection a person adds: the management server's HTTP edge
is stood in under the real GenieACS connector and the integrator's carrier. The
connection, its test and sending are the pages'. Written new, not run.

Where each answer is known from:
- the requests: the connector's own client (dotmac-connector-genieacs client.py);
- 200 done and 202 waiting, a task that stays until the device calls in, a fault
  beside its task, an unchanged value not sent, 404 for a task already gone: the
  connector's test support (tests/acs_support.py), which says it copies what
  GenieACS 1.2.13 was seen to do;
- assumed, seen on no device: the values and names, that a whole document is
  read where a projection was asked, that a reset device answers reads at once,
  and fault cwmp.9007 for a value a device won't take; every value is a
  string; a waiting order never expires; after a reset only the bootstrap time
  moves; an offline device takes any value when it calls in; never busy, never
  a refused login.

Anything else asked of it fails the walk.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta, tzinfo
from typing import Any
from urllib.parse import unquote

import httpx
from dotmac_connector_genieacs.plugin import GenieAcsPlugin
from dotmac_integration import ConnectorRegistry, connector_source, provisioning
from dotmac_integration.device_carrier import IntegratorCarrier
from dotmac_kernel.testing.commands import planted
from dotmac_network_control import tasks

from tests.scenarios.browser import browsers
from tests.scenarios.journey import Held
from tests.scenarios.people import Cast
from tests.scenarios.queued import queues_a_run, run_queued
from tests.scenarios.staff_browser import signs_in

_LONG_AGO = "2000-01-01T00:00:00.000Z"


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class Unit:
    """One device: what it really holds, and what the server last read."""

    def __init__(self, serial: str, values: dict[str, object]) -> None:
        self.serial = serial
        self.real = {path: [value, "xsd:string"] for path, value in values.items()}
        self.factory = copy.deepcopy(self.real)
        self.stored = copy.deepcopy(self.real)
        self.read_at: dict[str, str] = {}
        self.online = True
        self.informed = _now()
        self.bootstrapped = _LONG_AGO
        #: Values it answers "done" for and does not take.
        self.keeps: set[str] = set()
        #: Values it answers with a fault.
        self.refuses: set[str] = set()

    def holds(self, path: str) -> object:
        return self.real[path][0]


class Acs:
    def __init__(self) -> None:
        self.units: dict[str, Unit] = {}
        self.queued: dict[str, dict[str, Any]] = {}
        self.faults: dict[str, dict[str, Any]] = {}
        #: Every change asked for, as (device, task name).
        self.sent: list[tuple[str, str]] = []
        self._made = 0

    def add(self, device: str, serial: str, values: dict[str, object]) -> Unit:
        self.units[device] = Unit(serial, values)
        return self.units[device]

    def handle(self, request: httpx.Request) -> httpx.Response:
        parts = [unquote(part) for part in request.url.path.strip("/").split("/")]
        if request.method == "GET":
            query = json.loads(request.url.params["query"])
            return httpx.Response(200, json=self._rows(parts[0], query))
        if request.method == "DELETE" and parts[0] in ("tasks", "faults"):
            store = self.queued if parts[0] == "tasks" else self.faults
            return httpx.Response(200 if store.pop(parts[1], None) else 404)
        assert request.method == "POST" and parts[0] == "devices", (
            "the ACS was asked something no walk expects",
            request.method,
            parts,
        )
        return self._task(parts[1], json.loads(request.content))

    def _rows(self, collection: str, query: dict[str, Any]) -> list[dict[str, Any]]:
        if collection == "devices":
            serial = query.get("_deviceId._SerialNumber")
            return [
                self._document(device, unit)
                for device, unit in self.units.items()
                if query.get("_id") == device or unit.serial == serial
            ]
        store = {"tasks": self.queued, "faults": self.faults}[collection]
        return [row for row in store.values() if row["device"] == query["device"]]

    def _document(self, device: str, unit: Unit) -> dict[str, Any]:
        document: dict[str, Any] = {
            "_id": device,
            "_deviceId": {"_SerialNumber": unit.serial},
            "_lastInform": unit.informed,
            "_lastBoot": _LONG_AGO,
            "_lastBootstrap": unit.bootstrapped,
        }
        for path, (value, kind) in unit.stored.items():
            *parents, leaf = path.split(".")
            node = document
            for part in parents:
                node = node.setdefault(part, {})
            node[leaf] = {
                "_value": value,
                "_type": kind,
                "_writable": True,
                "_timestamp": unit.read_at.get(path, _LONG_AGO),
            }
        return document

    def _task(self, device: str, task: dict[str, Any]) -> httpx.Response:
        unit = self.units.get(device)
        if unit is None:
            return httpx.Response(404)
        self._made += 1
        number = f"{int(datetime.now(UTC).timestamp()):08x}{self._made:016x}"
        task.pop("expiry", None)
        held = {**task, "_id": number, "device": device, "timestamp": _now()}
        name = task["name"]
        if name != "getParameterValues":
            self.sent.append((device, name))
        if not unit.online:
            self.queued[number] = held
            return httpx.Response(202, json=held)
        unit.informed = _now()
        asked = {path for path, *_ in task.get("parameterValues", ())}
        if asked & unit.refuses:
            self.queued[number] = held
            self.faults[f"{device}:task_{number}"] = {
                "_id": f"{device}:task_{number}",
                "device": device,
                "channel": f"task_{number}",
                "code": "cwmp.9007",
            }
            return httpx.Response(202, json=held)
        self._carry_out(unit, task)
        return httpx.Response(200, json=held)

    def _carry_out(self, unit: Unit, task: dict[str, Any]) -> None:
        if task["name"] == "getParameterValues":
            for path in task["parameterNames"]:
                if path in unit.real:
                    unit.stored[path] = list(unit.real[path])
                    unit.read_at[path] = _now()
        elif task["name"] == "setParameterValues":
            for path, value, kind in task["parameterValues"]:
                if path not in unit.real or unit.stored[path][0] == value:
                    continue
                if path not in unit.keeps:
                    unit.real[path] = [value, kind]
                    unit.stored[path] = [value, kind]
        else:
            assert task["name"] == "factoryReset", task["name"]
            unit.real = copy.deepcopy(unit.factory)
            unit.bootstrapped = _now()

    def calls_in(self, device: str) -> None:
        """The device informs: what waited for it runs and leaves the queue."""
        unit = self.units[device]
        unit.online, unit.informed = True, _now()
        for number, task in list(self.queued.items()):
            if task["device"] == device:
                self._carry_out(unit, task)
                del self.queued[number]


def carried(cast: Cast) -> None:
    """The integrator's minute job and its worker, until nothing more is due."""
    for _ in range(6):
        cast.run_job("integration", "engine_tick")
        if not run_queued(cast, "integration:provision", "intg.provision:%"):
            return
    raise AssertionError("the integrator never came to rest")


def job_round(cast: Cast) -> None:
    """The device job, what it queued carried, and the job again to hear of it."""
    cast.run_job("network_control", "device_run")
    carried(cast)
    cast.run_job("network_control", "device_run")


class _AMinuteOn(datetime):
    """The integrator's clock, past its first wait."""

    @classmethod
    def now(cls, tz: tzinfo | None = None) -> datetime:  # type: ignore[override]
        return datetime.now(tz) + timedelta(seconds=61)


def asked_again(cast: Cast) -> None:
    """A change still open is asked about after a minute. The integrator's own
    clock is moved (an edge, the EIGHTY-THIRD's yes); nothing else is."""
    with planted(provisioning, "datetime", _AMinuteOn):
        job_round(cast)


@contextmanager
def acs_connection(cast: Cast, held: Held, far: Acs) -> Iterator[str]:
    """An administrator adds the connection, tests it and turns it on. Yields
    its name; the integrator carries for the network module meanwhile.

    Needs the app key the connection is sealed with and the brand's address."""
    registry = ConnectorRegistry(
        (GenieAcsPlugin(transport=httpx.MockTransport(far.handle)),)
    )
    before = tasks.carrier()
    connector_source.install_connector_source(lambda: registry)
    tasks.install_carrier(IntegratorCarrier())
    name = f"Walk ACS {held.run[:8]}"
    try:
        with browsers(cast) as another:
            office = another()
            signs_in(cast, held, office, f"connector admin {held.run[:12]}", "admin")
            new = office.open("/admin/connections/new?kind=genieacs")
            made = office.send(
                new,
                "/admin/connections/new",
                kind="genieacs",
                name=name,
                c_address="192.0.2.10",
                c_port="7557",
                c_tls="on",
                allowed_range="192.0.2.0/24",
            )
            assert made.status_code == 303, "the connection was not added"
            address = made.headers["location"]
            with queues_a_run(cast, "integration:connection_test", "connection_test:%"):
                tried = office.send(
                    office.open(address), f"{address}/test", activate="on"
                )
                assert tried.status_code == 303, "the test was not asked for"
            page = office.open(address)
            assert f'{address}/pause"' in page.text, "not turned on"
            yield name
    finally:
        tasks.install_carrier(before)  # type: ignore[arg-type]
        connector_source.install_connector_source(None)
