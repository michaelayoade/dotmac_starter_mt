"""A small stand-in for the management interface, and the request builders.

It keeps the two things the real server keeps apart: what each device really
holds, and what the server last read from it. Values are invented; addresses are
from the documentation ranges.
"""

from __future__ import annotations

import copy
import json
from typing import Any
from urllib.parse import unquote
from uuid import uuid4

import httpx
from dotmac_connector_genieacs import (
    AUTOMATION_CHANGE_CAPABILITY,
    DEVICE_CHANGE_CAPABILITY,
    FACTORY_RESET_CAPABILITY,
    FIRMWARE_CAPABILITY,
)
from dotmac_integration.spi import (
    ProvisionApplyRequest,
    ProvisionCancelRequest,
    ProvisionObserveRequest,
    ProvisionStep,
    QueryRequest,
)

ADDRESS = "192.0.2.10"
PORT = 7557
FS_PORT = 7567
IMAGE = b"invented image"
CONFIG: dict[str, object] = {
    "address": ADDRESS,
    "port": PORT,
    "tls": False,
    "file_server_port": FS_PORT,
    "automation_prefix": "auto-",
    "_network_targets": [
        {"cidr": "192.0.2.0/24", "protocol": "tcp", "first_port": p, "last_port": p}
        for p in (PORT, FS_PORT)
    ],
}

SSID = "InternetGatewayDevice.LAN.1.WLAN.1.SSID"
KEY = "InternetGatewayDevice.LAN.1.WLAN.1.KeyPassphrase"
CHANNEL = "InternetGatewayDevice.LAN.1.WLAN.1.Channel"
MAPPING = "InternetGatewayDevice.WAN.1.Mapping"
VERSION = "InternetGatewayDevice.DeviceInfo.SoftwareVersion"


def typed(value: object, kind: str = "xsd:string") -> dict[str, object]:
    return {"value": value, "type": kind}


def apply_request(
    operation: str,
    body: dict[str, object],
    *,
    config: dict[str, object] | None = None,
    secrets: dict[str, object] | None = None,
    capability: str = DEVICE_CHANGE_CAPABILITY,
) -> ProvisionApplyRequest:
    capability = {
        "automation.put": AUTOMATION_CHANGE_CAPABILITY,
        "automation.remove": AUTOMATION_CHANGE_CAPABILITY,
        "device.factory_reset": FACTORY_RESET_CAPABILITY,
        "firmware.download": FIRMWARE_CAPABILITY,
    }.get(operation, capability)
    return ProvisionApplyRequest(
        capability_id=capability,
        command_id="command-1",
        operation_ref="operation-1",
        plan_hash="0" * 64,
        step=ProvisionStep(
            step_key="step-1",
            endpoint_code=operation,
            input={"operation": operation, **body},
        ),
        config=CONFIG if config is None else config,
        secrets=secrets or {},
        idempotency_key="key-1",
    )


def observe_request(sent: ProvisionApplyRequest, ref: str | None = None) -> Any:
    return ProvisionObserveRequest(
        capability_id=sent.capability_id,
        command_id=sent.command_id,
        operation_ref=sent.operation_ref,
        plan_hash=sent.plan_hash,
        step_key=sent.step.step_key,
        provider_operation_ref=ref or "",
        target=dict(sent.step.input),
        config=sent.config,
        secrets=sent.secrets,
    )


def cancel_request(sent: ProvisionApplyRequest, ref: str | None = None) -> Any:
    return ProvisionCancelRequest(
        capability_id=sent.capability_id,
        command_id=sent.command_id,
        operation_ref=sent.operation_ref,
        plan_hash=sent.plan_hash,
        step_key=sent.step.step_key,
        provider_operation_ref=ref or "",
        target=dict(sent.step.input),
        reason="withdrawn",
        idempotency_key="key-1:cancel",
        config=sent.config,
        secrets=sent.secrets,
    )


def query(
    capability: str,
    payload: dict[str, object],
    *,
    config: dict[str, object] | None = None,
    secrets: dict[str, object] | None = None,
) -> QueryRequest:
    return QueryRequest(
        installation_id=uuid4(),
        capability_id=capability,
        payload=payload,
        config=CONFIG if config is None else config,
        secrets=secrets or {},
    )


class FakeAcs:
    """Switches: ``online``, ``lose``, ``slow``, ``fault``, ``drop``, ``only``,
    ``busy``, ``login``. It copies what GenieACS 1.2.13 was seen to do: an
    unchanged value is not sent, a fault stays beside its task, a deleted task
    that is gone answers 404, and a failed download leaves only its fault."""

    def __init__(self) -> None:
        self.real: dict[str, Any] = {
            SSID: ["old-net", "xsd:string", True],
            KEY: ["old-key", "xsd:string", True],
            CHANNEL: [1, "xsd:unsignedInt", True],
            VERSION: ["v1", "xsd:string", False],
            f"{MAPPING}.1.Name": ["first", "xsd:string", True],
        }
        self.factory = copy.deepcopy(self.real)
        self.cache = copy.deepcopy(self.real)
        self.cache[KEY] = ["", "xsd:string", True]
        self.read_at: dict[str, str] = {}
        self.tasks: dict[str, dict[str, Any]] = {}
        self.faults: dict[str, dict[str, Any]] = {}
        self.presets: dict[str, dict[str, Any]] = {}
        self.provisions: dict[str, dict[str, Any]] = {}
        self.files = {
            "v2": {
                "fileType": "1 Firmware Upgrade Image",
                "oui": "000000",
                "productClass": "model-1",
                "version": "v2",
            }
        }
        self.markers = {"_lastBoot": "t0", "_lastBootstrap": "t0"}
        self.sent: list[dict[str, Any]] = []  # change tasks received
        self.delivered: list[str] = []  # parameters that reached the device
        self.requests: list[tuple[str, str]] = []
        self.online = True
        self.lose: str | None = None  # task name whose answer is lost
        self.slow: str | None = None  # task name that times out after arriving
        self.fault: str | None = None  # task name the device faults
        self.drop: str | None = None  # task name obeyed before the link is lost
        self.only: set[str] | None = None  # parameters the device accepts
        self.busy = False  # in a session: tasks cannot be deleted
        self.stale = 0  # reads it finishes without asking the device
        self.boot_on_reboot = True
        self.down = False
        self.login: tuple[str, str] | None = None
        self.counter = 0
        self.last_inform = "2029-12-31T23:59:00.000Z"
        self.add_then_fault = False
        self.late = False  # queued, and already taken by a starting session
        self.ticks = 0

    def now(self) -> str:
        self.ticks += 1
        return f"2030-01-01T00:00:00.{self.ticks:06d}Z"

    # -- transport ----------------------------------------------------------

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("down", request=request)
        if request.url.port == FS_PORT:
            return httpx.Response(200, content=IMAGE)
        if self.login is not None:
            expected = httpx.BasicAuth(*self.login)
            wanted = next(expected.auth_flow(httpx.Request("GET", request.url)))
            if request.headers.get("authorization") != wanted.headers["authorization"]:
                return httpx.Response(401)
        path = request.url.path
        self.requests.append((request.method, path))
        parts = [unquote(p) for p in path.strip("/").split("/")]
        query_ = json.loads(request.url.params.get("query", "{}"))
        if request.method == "GET":
            return self.read(parts[0], query_)
        if request.method == "DELETE":
            if parts[0] == "tasks" and self.busy:
                return httpx.Response(503)
            store = getattr(self, parts[0])
            return httpx.Response(200 if store.pop(parts[1], None) else 404)
        if request.method == "PUT":
            if parts[0] == "provisions":
                self.provisions[parts[1]] = {
                    "_id": parts[1],
                    "script": request.content.decode(),
                }
            else:
                self.presets[parts[1]] = {
                    "_id": parts[1],
                    **json.loads(request.content),
                }
            if self.lose == "PUT":
                raise httpx.ReadError("cut", request=request)
            return httpx.Response(200)
        return self.task(request, parts[1], json.loads(request.content))

    def read(self, collection: str, query_: dict[str, Any]) -> httpx.Response:
        if collection == "devices":
            wanted = query_.get("_id") or query_.get("_deviceId._SerialNumber")
            doc = self.document()
            if wanted is None:
                held = {f"_deviceId.{k}": v for k, v in doc["_deviceId"].items()}
                rows = [doc] if all(held.get(k) == v for k, v in query_.items()) else []
            else:
                rows = [doc] if wanted in ("unit-1", "serial-1") else []
        elif collection in ("tasks", "faults"):
            rows = [
                r
                for r in getattr(self, collection).values()
                if r.get("device") == query_["device"]
            ]
        elif collection == "files":
            found = self.files.get(query_["_id"])
            rows = [{"_id": query_["_id"], "metadata": found}] if found else []
        else:
            found = getattr(self, collection).get(query_["_id"])
            rows = [found] if found else []
        return httpx.Response(200, json=rows)

    def document(self) -> dict[str, Any]:
        doc: dict[str, Any] = {
            "_id": "unit-1",
            "_deviceId": {
                "_SerialNumber": "serial-1",
                "_OUI": "000000",
                "_ProductClass": "model-1",
                "_Manufacturer": "maker",
            },
            "_lastInform": self.last_inform,
            **self.markers,
        }
        for path, (value, kind, writable) in self.cache.items():
            *parents, leaf = path.split(".")
            node = doc
            for part in parents:
                node = node.setdefault(part, {})
            node[leaf] = {
                "_value": value,
                "_type": kind,
                "_writable": writable,
                "_timestamp": self.read_at.get(path, "2000-01-01T00:00:00.000Z"),
            }
        return doc

    # -- tasks --------------------------------------------------------------

    def task(
        self, request: httpx.Request, device: str, task: dict[str, Any]
    ) -> httpx.Response:
        self.counter += 1
        # A task number starts with the second it was made (here 2030-01-01).
        task_id = f"70dbd880{self.counter:016x}"
        name = task["name"]
        life = task.pop("expiry", None)
        ordered = self.now()
        stored = {**task, "_id": task_id, "device": device, "timestamp": ordered}
        if life is not None:
            stored["expiry"] = "2999-01-01T00:00:00.000Z"
        if name not in ("getParameterValues", "refreshObject"):
            self.sent.append(task)
        status = 200
        if not self.online or (
            self.late and name not in ("getParameterValues", "refreshObject")
        ):
            self.tasks[task_id] = stored
            status = 202
        elif self.fault == name:
            if self.add_then_fault:  # made, then faulted while being read
                self.execute(task)
            self.tasks[task_id] = stored
            self.add_fault(device, task_id, "cwmp.9003", task)
            status = 202
        elif self.drop == name:
            self.execute(task)
            self.tasks[task_id] = stored
            self.add_fault(device, task_id, "session_terminated", task)
            status = 202
        else:
            self.execute(task)
        if self.lose == name:
            raise httpx.ReadError("cut", request=request)
        if self.slow == name:
            raise httpx.ReadTimeout("slow", request=request)
        return httpx.Response(status, json=stored)

    def add_fault(
        self, device: str, task_id: str, code: str, task: dict[str, Any]
    ) -> None:
        steps = (
            [["download", task["fileType"], task["fileName"], ""]]
            if task["name"] == "download"
            else []
        )
        fault_id = f"{device}:task_{task_id}"
        self.faults[fault_id] = {
            "_id": fault_id,
            "device": device,
            "channel": f"task_{task_id}",
            "code": code,
            "provisions": json.dumps(steps),
        }

    def execute(self, task: dict[str, Any]) -> None:
        name = task["name"]
        if name == "setParameterValues":
            for path, value, kind in task["parameterValues"]:
                if path not in self.real or self.cache[path][0] == value:
                    continue  # unchanged against the server's copy: not sent
                self.delivered.append(path)
                if self.only is None or path in self.only:
                    self.real[path] = [value, kind, True]
                    self.cache[path] = [value, kind, True]
        elif name == "getParameterValues" and self.stale:
            self.stale -= 1
        elif name == "getParameterValues":
            for path in task["parameterNames"]:
                if path in self.real:
                    self.cache[path] = list(self.real[path])
                    self.read_at[path] = self.now()
                    if path == KEY:
                        self.cache[path][0] = ""
        elif name == "refreshObject":
            prefix = task["objectName"] + "."
            for path in [p for p in self.cache if p.startswith(prefix)]:
                del self.cache[path]
            for path, entry in self.real.items():
                if path.startswith(prefix):
                    self.cache[path] = list(entry)
        elif name == "addObject":
            prefix = task["objectName"] + "."
            used = {
                int(p[len(prefix) :].split(".")[0])
                for p in self.real
                if p.startswith(prefix)
            }
            number = max(used, default=0) + 1
            self.real[f"{prefix}{number}.Name"] = ["", "xsd:string", True]
        elif name == "deleteObject":
            prefix = task["objectName"] + "."
            for path in [p for p in self.real if p.startswith(prefix)]:
                del self.real[path]
        elif name == "reboot" and self.boot_on_reboot:
            self.markers["_lastBoot"] = f"t{self.counter}"
        elif name == "factoryReset":
            self.real = copy.deepcopy(self.factory)
            self.markers["_lastBootstrap"] = f"t{self.counter}"
        elif name == "download":
            self.real[VERSION][0] = task["fileName"]

    def come_online(self) -> None:
        """The device informs: waiting tasks run and leave the queue."""
        self.online = True
        for task_id, task in list(self.tasks.items()):
            self.execute(task)
            del self.tasks[task_id]
