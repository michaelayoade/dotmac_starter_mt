"""Manifest, handlers and plugin for the GenieACS connector (SPI >=1.7).

Reads are REQUEST capabilities and changes are PROVISION ones, never both.

A step's ``endpoint_code`` names one of the fixed operations, and its input
repeats it as ``operation``: ``observe`` and ``cancel`` are given the input but
not the endpoint code, and they must know which change they are looking at.

The destination is a fleet-style target: the operator binds a CIDR, the
manifest declares the ceiling, and the connector refuses anything else before a
socket exists.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, Final

import httpx
from dotmac_integration.spi import (
    CapabilityDeclaration,
    ConnectorManifest,
    ConnectorMode,
    Diagnostic,
    EgressDeclaration,
    FleetPortRange,
    FleetTargetDeclaration,
    ProvisionApplyRequest,
    ProvisionCancelRequest,
    ProvisioningHandler,
    ProvisioningResult,
    ProvisionObserveRequest,
    ProvisionPlanRequest,
    ProvisionPlanResult,
    ProvisionResultStatus,
    QueryRequest,
    QueryResult,
    QueryStatus,
    RequestHandler,
    SecretBindingDeclaration,
    SpiRange,
)

from dotmac_connector_genieacs.client import (
    CONFIG_SCHEMA,
    PASSWORD_BINDING,
    AcsClient,
    AcsError,
    NotSent,
    Rejected,
    parse_config,
)
from dotmac_connector_genieacs.operations import (
    AUTOMATION_OPERATIONS,
    DEVICE_OPERATIONS,
    FIRMWARE_OPERATIONS,
    LOST,
    RESET_OPERATIONS,
    Refused,
    connected_since_order,
    one_change,
    result,
    same_task,
    stamped,
    task_of,
    waiting,
    withdraw,
)
from dotmac_connector_genieacs.queries import (
    DeviceUnknown,
    QueryInvalid,
    find_device,
    read_automation,
    read_faults,
    read_parameters,
    read_tasks,
    registered_devices,
)
from dotmac_connector_genieacs.scripts import SettingsInvalid

CONNECTOR_KEY: Final = "genieacs"
VERSION: Final = "0.1.0a1"

FIND_CAPABILITY: Final = "acs.device.find.v1"
REGISTERED_CAPABILITY: Final = "acs.device.registered.v1"
PARAMETER_CAPABILITY: Final = "acs.parameter.read.v1"
TASK_CAPABILITY: Final = "acs.task.read.v1"
FAULT_CAPABILITY: Final = "acs.fault.read.v1"
AUTOMATION_READ_CAPABILITY: Final = "acs.automation.read.v1"
DEVICE_CHANGE_CAPABILITY: Final = "acs.device.change.v1"
AUTOMATION_CHANGE_CAPABILITY: Final = "acs.automation.change.v1"
#: Their own contracts, so that the owner can permit, limit and pause each.
FACTORY_RESET_CAPABILITY: Final = "acs.device.factory_reset.v1"
FIRMWARE_CAPABILITY: Final = "acs.device.firmware.v1"

READ_CAPABILITIES: Final = (
    FIND_CAPABILITY,
    REGISTERED_CAPABILITY,
    PARAMETER_CAPABILITY,
    TASK_CAPABILITY,
    FAULT_CAPABILITY,
    AUTOMATION_READ_CAPABILITY,
)
_CHANGES: Final[dict[str, dict[str, Any]]] = {
    DEVICE_CHANGE_CAPABILITY: DEVICE_OPERATIONS,
    AUTOMATION_CHANGE_CAPABILITY: AUTOMATION_OPERATIONS,
    FACTORY_RESET_CAPABILITY: RESET_OPERATIONS,
    FIRMWARE_CAPABILITY: FIRMWARE_OPERATIONS,
}

#: The published contracts this connector claims to implement (ADR-0024 10).
_CONTRACTS: Final = {
    "acs.device.find.v1": (
        "3758d40856bb3c586d4172fa775a61da66ca8fdb9495008112a69cc4abfedda0"
    ),
    "acs.device.registered.v1": (
        "ef393814306ab3af84d4504be3e9c84f3f80c06c7b88e1d3d89a515382e341ad"
    ),
    "acs.parameter.read.v1": (
        "3f8d8ab3a4406d73a7a80d31fa90a5150a42890d438c2567ebf23e0eace6cc8f"
    ),
    "acs.task.read.v1": (
        "70891ca8ff94fabdee3523b6739895aff2eccf532fef057bb02bc58fb326a0b0"
    ),
    "acs.fault.read.v1": (
        "6f818569e2f3614a3e0f76a1d0019e8b18d3fec52f58fc37bb687bd42811a09b"
    ),
    "acs.automation.read.v1": (
        "fb36ec94f3a578a5481302fac51a4ff63b4477d0f5071ebc53ab3ba298c571f5"
    ),
    "acs.device.change.v1": (
        "30840917d5cbb3bb769ea3ea530168f24e78a08497206d3ac4871c95c21ed42c"
    ),
    "acs.device.factory_reset.v1": (
        "71ba00d25e381bc62f3f2add95a81143deb13cb14017727acdb78ad7f806070a"
    ),
    "acs.device.firmware.v1": (
        "e4aff257ab2b2d826fc26755d9015fdd9efa792201edb588eb1e4976d0492726"
    ),
    "acs.automation.change.v1": (
        "875c093b412ff1a32f021cdb8dcd3ca7bfa9a42a746f89d91826783a6075e597"
    ),
}

MANIFEST: Final = ConnectorManifest(
    connector_key=CONNECTOR_KEY,
    version=VERSION,
    spi_range=SpiRange.parse(">=1.7,<2.0"),
    capabilities=tuple(
        CapabilityDeclaration(
            capability_id=capability_id,
            config_schema=CONFIG_SCHEMA,
            claims_contract_digest=_CONTRACTS[capability_id],
            modes=frozenset(
                {
                    ConnectorMode.PROVISION
                    if capability_id in _CHANGES
                    else ConnectorMode.REQUEST
                }
            ),
        )
        for capability_id in (*READ_CAPABILITIES, *_CHANGES)
    ),
    secret_bindings=(
        SecretBindingDeclaration(
            name=PASSWORD_BINDING,
            required=False,
            description="Password of the management interface, when it asks for one.",
        ),
    ),
    egress=EgressDeclaration(hosts=()),
    fleet_targets=FleetTargetDeclaration(
        port_ranges=(
            FleetPortRange("tcp", 80, 80),
            FleetPortRange("tcp", 443, 443),
            FleetPortRange("tcp", 1024, 65535),
        )
    ),
)

_QUERY_CODES: Final = {
    "acs_timeout": QueryStatus.TIMEOUT,
    "login_refused": QueryStatus.UNAUTHORIZED_PROVIDER_SESSION,
    "login_missing": QueryStatus.UNAUTHORIZED_PROVIDER_SESSION,
    "acs_malformed": QueryStatus.MALFORMED_PROVIDER_RESPONSE,
    "config_invalid": QueryStatus.INVALID_QUERY,
    "target_refused": QueryStatus.INVALID_QUERY,
}


class AcsReads:
    def __init__(self, transport: httpx.BaseTransport | None) -> None:
        self._transport = transport

    def query(self, request: QueryRequest) -> QueryResult:
        payload, secrets = request.payload, request.secrets
        reads: dict[str, Callable[[AcsClient], dict[str, object]]] = {
            FIND_CAPABILITY: lambda c: find_device(c, payload),
            REGISTERED_CAPABILITY: lambda c: registered_devices(c, payload),
            PARAMETER_CAPABILITY: lambda c: read_parameters(c, payload, secrets),
            TASK_CAPABILITY: lambda c: read_tasks(c, payload),
            FAULT_CAPABILITY: lambda c: read_faults(c, payload),
            AUTOMATION_READ_CAPABILITY: lambda c: read_automation(c, payload),
        }
        read = reads.get(request.capability_id)
        if read is None:
            return QueryResult(QueryStatus.INVALID_QUERY)
        client = None
        try:
            client = AcsClient(request.config, secrets, transport=self._transport)
            return QueryResult(QueryStatus.SUCCEEDED, read(client))
        except DeviceUnknown:
            return QueryResult(QueryStatus.NOT_FOUND)
        except (QueryInvalid, SettingsInvalid, Refused):
            return QueryResult(QueryStatus.INVALID_QUERY)
        except AcsError as exc:
            return QueryResult(
                _QUERY_CODES.get(exc.code, QueryStatus.PROVIDER_UNAVAILABLE)
            )
        finally:
            if client is not None:
                client.close()


class AcsChanges:
    """Plan, apply, observe, cancel. Nothing here sends a change twice."""

    def __init__(self, transport: httpx.BaseTransport | None) -> None:
        self._transport = transport

    def plan(self, request: ProvisionPlanRequest) -> ProvisionPlanResult:
        # Accepted as authored. An invalid step is refused by `apply`, the only
        # place with a terminal answer: a raising `plan` is retried for ever.
        return ProvisionPlanResult(plan_hash=request.plan_hash, steps=request.steps)

    @staticmethod
    def _operation(
        capability_id: str,
        step_input: Mapping[str, object],
        secrets: Mapping[str, object],
    ):
        operations = _CHANGES.get(capability_id, {})
        body = dict(step_input)
        kind = operations.get(str(body.pop("operation", "")))
        if kind is None:
            raise Refused(ProvisionResultStatus.TERMINAL, "invalid_step")
        return kind(body, secrets)

    def apply(self, request: ProvisionApplyRequest) -> ProvisioningResult:
        client = None
        try:
            if request.step.input.get("operation") != request.step.endpoint_code:
                raise Refused(ProvisionResultStatus.TERMINAL, "invalid_step")
            operation = self._operation(
                request.capability_id, request.step.input, request.secrets
            )
            client = AcsClient(
                request.config, request.secrets, transport=self._transport
            )
            server = f"{client.config.address}:{client.config.port}"
            with one_change(server, operation.device):
                return operation.apply(client)
        except Refused as exc:
            return result(exc.status, exc.code)
        except Rejected as exc:
            return result(ProvisionResultStatus.TERMINAL, exc.code)
        except AcsError as exc:
            # Every failure once a change may be on the wire is answered inside
            # the operation; what reaches here happened before anything was sent.
            return result(ProvisionResultStatus.RETRYABLE, exc.code)
        finally:
            if client is not None:
                client.close()

    def observe(self, request: ProvisionObserveRequest) -> ProvisioningResult:
        client = None
        try:
            operation = self._operation(
                request.capability_id, request.target, request.secrets
            )
            client = AcsClient(
                request.config, request.secrets, transport=self._transport
            )
            return operation.observe(client, request.provider_operation_ref)
        except Refused as exc:
            if exc.code == "device_not_found":
                return result(ProvisionResultStatus.NOT_FOUND, exc.code)
            return result(exc.status, exc.code)
        except AcsError as exc:
            return result(ProvisionResultStatus.RETRYABLE, exc.code)
        finally:
            if client is not None:
                client.close()

    def cancel(self, request: ProvisionCancelRequest) -> ProvisioningResult:
        """Only a task still waiting can be withdrawn."""
        client = None
        try:
            operation = self._operation(
                request.capability_id, request.target, request.secrets
            )
            client = AcsClient(
                request.config, request.secrets, transport=self._transport
            )
            task = getattr(operation, "task", None)
            if task is not None:
                for item in waiting(client, operation.device):
                    task_id = str(item.get("_id"))
                    ref = task_of(request.provider_operation_ref or "")
                    if task_id != ref and not same_task(item, task):
                        continue
                    if ref not in (task_id, LOST, "") and ref:
                        continue  # the same order, placed again by someone else
                    if withdraw(client, operation.device, task_id) != "removed":
                        return result(
                            ProvisionResultStatus.AMBIGUOUS, "not_withdrawn", task_id
                        )
                    # The server can answer "deleted" for a task a session
                    # already took.
                    order = stamped(task_id, str(item.get("timestamp", "")))
                    if connected_since_order(client, operation.device, order) is not (
                        False
                    ):
                        return result(
                            ProvisionResultStatus.AMBIGUOUS,
                            "withdrawn_too_late",
                            task_id,
                        )
                    return result(ProvisionResultStatus.CANCELLED, ref=task_id)
                ref = request.provider_operation_ref
                came = connected_since_order(client, operation.device, ref or "")
                if came is False:  # it expired before the device came
                    return result(ProvisionResultStatus.CANCELLED, ref=ref)
                if came:
                    return result(ProvisionResultStatus.AMBIGUOUS, "too_late", ref)
            return result(ProvisionResultStatus.NOT_FOUND, "nothing_waiting")
        except Refused as exc:
            return result(exc.status, exc.code)
        except NotSent as exc:
            return result(ProvisionResultStatus.RETRYABLE, exc.code)
        except AcsError as exc:
            return result(ProvisionResultStatus.AMBIGUOUS, exc.code)
        finally:
            if client is not None:
                client.close()


#: What a change answers that a person or a rule reads. The engine drops the rest.
_ANSWER_FIELDS: Final = {
    DEVICE_CHANGE_CAPABILITY: frozenset(
        {
            "changed",
            "compared_with",
            "confirmed_at",
            "instance",
            "instances",
            "not_checked",
            "outcome",
            "restarted",
            "waiting",
        }
    ),
    FACTORY_RESET_CAPABILITY: frozenset({"restarted", "waiting"}),
    FIRMWARE_CAPABILITY: frozenset(
        {"changed", "confirmed_at", "observe_every_seconds", "waiting"}
    ),
    AUTOMATION_CHANGE_CAPABILITY: frozenset(
        {
            "changed",
            "device_service_checked",
            "devices",
            "found_version",
            "previous_version",
            "replaced",
            "wished_version",
        }
    ),
}


class GenieAcsPlugin:
    """Process-global plugin; ``transport`` is a seam for tests."""

    manifest: ConnectorManifest = MANIFEST
    historical_manifests: tuple[ConnectorManifest, ...] = ()
    answer_fields = _ANSWER_FIELDS
    #: Calls on one management server at once.
    device_sessions = {"change": 4, "read": 4}
    test_question = (FIND_CAPABILITY, {"serial_number": "CONNECTIONTEST"})
    modes: frozenset[ConnectorMode] = frozenset(
        {ConnectorMode.REQUEST, ConnectorMode.PROVISION}
    )

    def __init__(self, transport: httpx.BaseTransport | None = None) -> None:
        self._reads = AcsReads(transport)
        self._changes = AcsChanges(transport)

    def request_handler_for(self, capability_id: str) -> RequestHandler:
        self.manifest.require_declares(capability_id)
        return self._reads

    def provisioning_handler_for(self, capability_id: str) -> ProvisioningHandler:
        self.manifest.require_declares(capability_id)
        return self._changes

    def validate_connection(
        self, *, config: dict[str, object], secrets: dict[str, object]
    ) -> tuple[Diagnostic, ...]:
        """Shape and login presence only: no I/O."""
        try:
            parsed = parse_config(config)
        except NotSent as exc:
            return (Diagnostic(ok=False, code=exc.code),)
        if parsed.username is not None and not secrets.get(PASSWORD_BINDING):
            return (Diagnostic(ok=False, code="login_missing"),)
        found = [Diagnostic(ok=True, code="config_valid")]
        if not parsed.tls:  # a stated setting, private address only: still said
            found.append(Diagnostic(ok=True, code="plain_tcp_unencrypted"))
        return tuple(found)


PLUGIN: Final = GenieAcsPlugin()
