"""Manifest, handlers and plugin for the RouterOS connector (SPI >=1.7).

Reads are REQUEST capabilities and changes are PROVISION ones, never both. A
step's ``endpoint_code`` names one fixed operation and its input repeats it as
``operation``. There is no path, command or script a caller can pass.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from functools import partial
from hashlib import sha256
from typing import ClassVar, Final, Protocol
from uuid import UUID

from dotmac_integration.export_sink import sink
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

from dotmac_connector_routeros import blocks, changes, queries
from dotmac_connector_routeros.connection import (
    CONFIG_SCHEMA,
    PASSWORD_BINDING,
    Connect,
    Router,
    connect,
    integer,
    parse_router,
    require_target,
    with_device,
)
from dotmac_connector_routeros.errors import NotSent, Rejected, RouterError
from dotmac_connector_routeros.export import Exporter, export_config

CONNECTOR_KEY: Final = "routeros"
VERSION: Final = "0.1.0a1"
SSH_KEY_BINDING: Final = "router_ssh_key"

SYSTEM_CAPABILITY: Final = "router.system.read.v1"
INTERFACE_CAPABILITY: Final = "router.interface.read.v1"
RATE_CAPABILITY: Final = "router.interface.rate.v1"
SESSION_CAPABILITY: Final = "router.session.list.v1"
NEIGHBOR_CAPABILITY: Final = "router.neighbor.list.v1"
ROW_CAPABILITY: Final = "router.row.read.v1"
EXPORT_CAPABILITY: Final = "router.config.export.v1"
ROW_CHANGE_CAPABILITY: Final = "router.row.change.v1"
SESSION_END_CAPABILITY: Final = "router.session.end.v1"
#: Blocking one address is its own right; ``row.change`` edits the firewall,
#: routes and interfaces and is the sensitive one.
BLOCK_CHANGE_CAPABILITY: Final = "router.block.change.v1"
BLOCK_FIND_CAPABILITY: Final = "router.block.find.v1"

READ_CAPABILITIES: Final = (
    SYSTEM_CAPABILITY,
    INTERFACE_CAPABILITY,
    RATE_CAPABILITY,
    SESSION_CAPABILITY,
    NEIGHBOR_CAPABILITY,
    ROW_CAPABILITY,
    EXPORT_CAPABILITY,
    BLOCK_FIND_CAPABILITY,
)
_CHANGES: Final = {
    BLOCK_CHANGE_CAPABILITY: blocks.BLOCK_OPERATIONS,
    ROW_CHANGE_CAPABILITY: changes.ROW_OPERATIONS,
    SESSION_END_CAPABILITY: changes.SESSION_OPERATIONS,
}

#: The published contracts this connector claims to implement (ADR-0024 10).
_CONTRACTS: Final = {
    "router.system.read.v1": (
        "ea306513c06e992660541119e696c054cf384fd320e6b305b66769d1a26306e5"
    ),
    "router.interface.read.v1": (
        "5d3cb48b87a73a0ed583d25d945b8a97fbb3ad2d1c528df5c5af55dd3d35f65f"
    ),
    "router.interface.rate.v1": (
        "28931b4a837b8cf027a8600c4b64e626cb161bc086f1dea08677e612963c88e6"
    ),
    "router.session.list.v1": (
        "177c427576c137226e0d816e387a9956af94d83ae04228e04757c44ded692cb6"
    ),
    "router.neighbor.list.v1": (
        "65026b41033d8d224e407078fba3074e803f8e2f9e9c6fe6b85baa946f4f5174"
    ),
    "router.row.read.v1": (
        "4954bd55b34eec39e76575bc28f738f09f8ecf63a68b2f43daab3e6f28a22f83"
    ),
    "router.config.export.v1": (
        "e46e8e76454b4994c84029eb1d3d06f7da52f5a5c3a016223951edc0c6d59cc1"
    ),
    "router.block.find.v1": (
        "e974a3d54246e4daf8106f5951460279d198480e2947415a7c13cc23d74bc908"
    ),
    "router.row.change.v1": (
        "e1b14fe5f80f6a5606ea121a6b99586b62327f3037c1d0d2318b098750f2beed"
    ),
    "router.session.end.v1": (
        "388690b7dbc420e8e63aeab7464549fbb567af54f41c3cebbc8f47346f7a703c"
    ),
    "router.block.change.v1": (
        "bf5a5fac9520e854f165751690aa497daddc0e28fec9ef87bdb6094dbbf22db6"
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
            required=True,
            description="Password of the API or REST user.",
        ),
        SecretBindingDeclaration(
            name=SSH_KEY_BINDING,
            required=False,
            description="Private key of the SSH export user.",
        ),
    ),
    egress=EgressDeclaration(hosts=()),
    fleet_targets=FleetTargetDeclaration(
        port_ranges=(
            FleetPortRange("tcp", 22, 22),
            FleetPortRange("tcp", 80, 80),
            FleetPortRange("tcp", 443, 443),
            FleetPortRange("tcp", 1024, 65535),
        )
    ),
)


class ExportSink(Protocol):
    """The host's sealed store: an export leaves the connector only through it."""

    def __call__(self, *, installation_id: UUID, content: bytes) -> str:
        """Store the bytes sealed and return a reference to them."""
        ...


_CONFIGURATION: Final = frozenset(
    {"config_invalid", "target_refused", "serial_required", "router_identity_mismatch"}
)


def _status(code: str) -> QueryStatus:
    if code in _CONFIGURATION - {"router_identity_mismatch"}:
        return QueryStatus.INVALID_QUERY
    if code in {
        "login_refused",
        "router_identity_mismatch",
        "login_missing",
        "certificate_untrusted",
        "certificate_mismatch",
        "host_key_mismatch",
        "key_unreadable",
    }:
        return QueryStatus.UNAUTHORIZED_PROVIDER_SESSION
    if code in {"connect_timeout", "read_timeout"}:
        return QueryStatus.TIMEOUT
    if code in {"reply_malformed", "reply_too_large", "export_incomplete"}:
        return QueryStatus.MALFORMED_PROVIDER_RESPONSE
    return QueryStatus.PROVIDER_UNAVAILABLE


#: Said in health and in the system read for a router set to ``tls: false``.
PLAIN_TCP: Final = "plain_tcp_unencrypted"
NOT_PROOF: Final = "serial_is_not_proof"


class RouterReads:
    def __init__(
        self, connector: Connect, exporter: Exporter, sink: ExportSink | None
    ) -> None:
        self._connect = connector
        self._exporter = exporter
        self._sink = sink

    def query(self, request: QueryRequest) -> QueryResult:
        secrets = request.secrets
        try:
            config, payload = with_device(request.config, request.payload)
            if request.capability_id == EXPORT_CAPABILITY:
                return self._export(request, config, payload)
            router = parse_router(config, secrets)
            reads: dict[str, Callable[..., dict[str, object]]] = {
                SYSTEM_CAPABILITY: queries.read_system,
                INTERFACE_CAPABILITY: queries.read_interfaces,
                RATE_CAPABILITY: queries.read_rate,
                SESSION_CAPABILITY: queries.read_sessions,
                NEIGHBOR_CAPABILITY: queries.read_neighbors,
                BLOCK_FIND_CAPABILITY: partial(
                    queries.find_blocks,
                    owner_mark=router.owner_mark,
                    block_lists=router.block_lists,
                    limit=router.max_block_addresses,
                ),
                ROW_CAPABILITY: partial(
                    queries.read_rows, secrets=secrets, owner_mark=router.owner_mark
                ),
            }
            read = reads.get(request.capability_id)
            if read is None:
                return QueryResult(QueryStatus.INVALID_QUERY)
            wire = self._connect(router)
            try:
                seen = read(wire, payload=payload)
                if request.capability_id == SYSTEM_CAPABILITY and not router.trust.tls:
                    seen["warnings"] = [PLAIN_TCP, NOT_PROOF]
                return QueryResult(QueryStatus.SUCCEEDED, seen)
            finally:
                wire.close()
        except (queries.QueryInvalid, changes.Refused):
            return QueryResult(QueryStatus.INVALID_QUERY)
        except Rejected:
            return QueryResult(QueryStatus.PROVIDER_UNAVAILABLE)
        except RouterError as exc:
            return QueryResult(_status(exc.code))

    def _export(
        self,
        request: QueryRequest,
        config: Mapping[str, object],
        payload: Mapping[str, object],
    ) -> QueryResult:
        secrets = request.secrets
        if payload:
            return QueryResult(QueryStatus.INVALID_QUERY)
        if self._sink is None:  # nowhere safe to put it: do not even log in
            return QueryResult(QueryStatus.PROVIDER_UNAVAILABLE)
        router = parse_router(config, secrets)
        port = integer(config, "ssh_port", 22, 65535)
        require_target(config, router.address, port)
        host_key = config.get("ssh_host_key")
        if not isinstance(host_key, str) or not host_key:
            return QueryResult(QueryStatus.INVALID_QUERY)
        key = secrets.get(SSH_KEY_BINDING)
        text = self._exporter(
            address=router.address,
            port=port,
            username=str(config.get("ssh_username") or router.username),
            password=None if key else router.password,
            private_key=str(key) if key else None,
            host_key=host_key,
            show_sensitive=config.get("export_show_sensitive") is True,
            connect_timeout=router.connect_timeout,
            read_timeout=router.read_timeout,
        )
        content = text.encode("utf-8")
        try:
            reference = self._sink(
                installation_id=request.installation_id, content=content
            )
        except Exception:  # the store's words may quote what it was given
            return QueryResult(QueryStatus.PROVIDER_UNAVAILABLE)
        return QueryResult(
            QueryStatus.SUCCEEDED,
            {
                "reference": reference,
                "sha256": sha256(content).hexdigest(),
                "bytes": len(content),
                "lines": content.count(b"\n"),
            },
        )


class RouterChanges:
    """Plan, apply, observe, cancel. Nothing here sends a change twice."""

    def __init__(self, connector: Connect) -> None:
        self._connect = connector

    def plan(self, request: ProvisionPlanRequest) -> ProvisionPlanResult:
        # Accepted as authored. An invalid step is refused by `apply`, the only
        # place with a terminal answer: a raising `plan` is retried for ever.
        return ProvisionPlanResult(plan_hash=request.plan_hash, steps=request.steps)

    @staticmethod
    def _change(
        capability_id: str,
        step_input: Mapping[str, object],
        config: Mapping[str, object],
        secrets: Mapping[str, object],
    ) -> tuple[Router, changes.Change | blocks.BlockChange]:
        config, body = with_device(config, step_input)
        operation = str(body.pop("operation", ""))
        if operation not in _CHANGES.get(capability_id, ()):
            raise changes.Refused(ProvisionResultStatus.TERMINAL, "invalid_step")
        router = parse_router(config, secrets)
        if capability_id == BLOCK_CHANGE_CAPABILITY:
            return router, blocks.BlockChange(operation, body, router)
        return router, changes.build(
            operation,
            body,
            secrets,
            router.mark,
            block_lists=router.block_lists,
            session_tolerance=router.session_tolerance,
        )

    def apply(self, request: ProvisionApplyRequest) -> ProvisioningResult:
        try:
            if request.step.input.get("operation") != request.step.endpoint_code:
                raise changes.Refused(ProvisionResultStatus.TERMINAL, "invalid_step")
            router, change = self._change(
                request.capability_id,
                request.step.input,
                request.config,
                request.secrets,
            )
            key = f"{router.address}:{router.port}"
            with changes.one_change(key, router.change_wait):
                wire = self._connect(router)
                try:
                    return change.apply(
                        changes.Session(wire, partial(self._connect, router))
                    )
                finally:
                    wire.close()
        except changes.Refused as exc:
            return changes.result(exc.status, exc.code)
        except RouterError as exc:
            # What may have been written is answered inside `apply`; what
            # reaches here failed before anything was sent.
            refused = exc.code in _CONFIGURATION
            return changes.result(
                ProvisionResultStatus.TERMINAL
                if refused
                else ProvisionResultStatus.RETRYABLE,
                exc.code,
            )

    def observe(self, request: ProvisionObserveRequest) -> ProvisioningResult:
        try:
            router, change = self._change(
                request.capability_id,
                request.target,
                request.config,
                request.secrets,
            )
            wire = self._connect(router)
            try:
                found = change.holds(wire)
            finally:
                wire.close()
        except changes.Refused as exc:
            return changes.result(exc.status, exc.code)
        except RouterError as exc:
            return changes.result(ProvisionResultStatus.RETRYABLE, exc.code)
        if change.unreadable:
            return changes.result(ProvisionResultStatus.NOT_FOUND, "cannot_tell")
        if found is None:
            return changes.result(ProvisionResultStatus.NOT_FOUND, "not_applied")
        return changes.result(ProvisionResultStatus.SUCCEEDED, ref=found)

    def cancel(self, request: ProvisionCancelRequest) -> ProvisioningResult:
        """A router holds no waiting work, so there is nothing to withdraw."""
        return changes.result(ProvisionResultStatus.NOT_FOUND, "nothing_waiting")


class RouterOsPlugin:
    """``export_sink`` is the host's sealed store; ``connector`` and ``exporter``
    are seams for tests."""

    manifest: ConnectorManifest = MANIFEST
    historical_manifests: tuple[ConnectorManifest, ...] = ()
    device_sessions: ClassVar[Mapping[str, int]] = {"change": 1, "read": 1}
    test_question: ClassVar[tuple[str, Mapping[str, object]]] = (SYSTEM_CAPABILITY, {})
    #: Row and session changes answer with a status and a reference only.
    answer_fields: ClassVar[Mapping[str, frozenset[str]]] = {
        BLOCK_CHANGE_CAPABILITY: frozenset({"active", "changed", "held_by"})
    }
    modes: frozenset[ConnectorMode] = frozenset(
        {ConnectorMode.REQUEST, ConnectorMode.PROVISION}
    )

    def __init__(
        self,
        export_sink: ExportSink | None = None,
        *,
        connector: Connect = connect,
        exporter: Exporter = export_config,
    ) -> None:
        self._reads = RouterReads(connector, exporter, export_sink)
        self._changes = RouterChanges(connector)

    def request_handler_for(self, capability_id: str) -> RequestHandler:
        self.manifest.require_declares(capability_id)
        return self._reads

    def provisioning_handler_for(self, capability_id: str) -> ProvisioningHandler:
        self.manifest.require_declares(capability_id)
        return self._changes

    def validate_connection(
        self, *, config: dict[str, object], secrets: dict[str, object]
    ) -> tuple[Diagnostic, ...]:
        """Shape, target and login presence only: no I/O."""
        try:
            router = parse_router(config, secrets, validating=True)
        except NotSent as exc:
            return (Diagnostic(ok=False, code=exc.code),)
        found = [Diagnostic(ok=True, code="configuration_valid")]
        if not router.trust.tls:  # allowed, but never silently
            found.append(Diagnostic(ok=True, code=PLAIN_TCP))
            found.append(Diagnostic(ok=True, code=NOT_PROOF))
        return tuple(found)


#: In an application an export goes to the integrator's sealed store.
PLUGIN: Final = RouterOsPlugin(export_sink=sink)
