"""One read of a switch, radio or power unit: is it there, for how long, and
what the named interfaces carry.

Traffic is answered as the counts themselves: whoever keeps the readings keeps
the last one and works out the rate between two rounds.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, ClassVar, Final

from dotmac_integration.spi import (
    CapabilityDeclaration,
    ConnectorManifest,
    ConnectorMode,
    Diagnostic,
    EgressDeclaration,
    FleetPortRange,
    FleetTargetDeclaration,
    QueryRequest,
    QueryResult,
    QueryStatus,
    RequestHandler,
    SecretBindingDeclaration,
    SpiRange,
    bound_network_targets,
    checked_address,
    require_network_target,
    require_not_ours,
)

from dotmac_connector_snmp.wire import Device, PysnmpSession, Session, SnmpError

CAPABILITY: Final = "device.snmp.read.v1"
COMMUNITY: Final = "snmp_community"
AUTH_PASSWORD: Final = "snmp_auth_password"  # nosec B105
PRIV_PASSWORD: Final = "snmp_priv_password"  # nosec B105
_UPTIME: Final = "1.3.6.1.2.1.1.3.0"
_NAMES: Final = "1.3.6.1.2.1.31.1.1.1.1"
_STATE: Final = "1.3.6.1.2.1.2.2.1.8"
_IN: Final = "1.3.6.1.2.1.31.1.1.1.6"
_OUT: Final = "1.3.6.1.2.1.31.1.1.1.10"
_MOST_INTERFACES: Final = 32

CONFIG_SCHEMA: Final[dict[str, object]] = {
    "type": "object",
    "additionalProperties": False,
    # the port the address range is allowed on
    "required": ["port"],
    "properties": {
        "address": {"type": "string", "minLength": 1},
        "port": {"type": "integer", "minimum": 1, "maximum": 65535},
        "username": {"type": "string", "maxLength": 64},
        "timeout_seconds": {"type": "number", "minimum": 1, "maximum": 30},
        "retries": {"type": "integer", "minimum": 0, "maximum": 3},
        # SNMP v3 that checks who asks but hides nothing: only when chosen
        "without_secrecy": {"type": "boolean", "default": False},
    },
}

MANIFEST: Final = ConnectorManifest(
    connector_key="snmp",
    version="0.1.0a1",
    spi_range=SpiRange.parse(">=1.9,<2.0"),
    capabilities=(
        CapabilityDeclaration(
            CAPABILITY, CONFIG_SCHEMA, modes=frozenset({ConnectorMode.REQUEST})
        ),
    ),
    secret_bindings=(
        SecretBindingDeclaration(
            name=COMMUNITY,
            required=False,
            description="Read community, for a device without SNMP v3.",
        ),
        SecretBindingDeclaration(
            name=AUTH_PASSWORD,
            required=False,
            description="SNMP v3 authentication password (SHA-256).",
        ),
        SecretBindingDeclaration(
            name=PRIV_PASSWORD,
            required=False,
            description="SNMP v3 privacy password (AES).",
        ),
    ),
    egress=EgressDeclaration(hosts=()),
    fleet_targets=FleetTargetDeclaration(
        port_ranges=(
            FleetPortRange("udp", 161, 161),
            FleetPortRange("udp", 1024, 65535),
        )
    ),
)


def _unprotected(config: Mapping[str, object], secrets: Mapping[str, object]) -> bool:
    """A v3 user without the check password, or without secrecy not chosen."""
    if not secrets.get(AUTH_PASSWORD):
        return True
    return not (secrets.get(PRIV_PASSWORD) or config.get("without_secrecy") is True)


def _device(
    config: Mapping[str, object],
    payload: Mapping[str, object],
    secrets: Mapping[str, str],
    refuse_ours: Callable[[str], None],
) -> Device:
    # a connection with an address of its own never takes another
    own, named = config.get("address"), payload.get("device_address")
    if own and named:
        raise SnmpError("target_refused")
    address = str(own or named or "")
    port = int(str(config.get("port") or 161))
    try:
        bound = bound_network_targets(config)
        # a plain address only: a name is never looked up for a device
        require_network_target(bound, address=address, port=port, protocol="udp")
        # never this computer, link-local or a cloud's own address, and never
        # one of the app's services, whatever the range covers; at every reading
        address = checked_address(bound, address, port, protocol="udp")
        refuse_ours(address)
    except Exception:
        raise SnmpError("target_refused") from None
    user = str(config.get("username") or "")
    community = secrets.get(COMMUNITY) or ""
    if not user and not community:
        raise SnmpError("login_missing")
    if user and _unprotected(config, secrets):
        raise SnmpError("login_unprotected")
    return Device(
        address=address,
        port=port,
        timeout=float(str(config.get("timeout_seconds") or 3)),
        retries=int(str(config.get("retries", 1))),
        community="" if user else community,
        user=user,
        auth_password=secrets.get(AUTH_PASSWORD) or "",
        priv_password=secrets.get(PRIV_PASSWORD) or "",
    )


def read(session: Session, device: Device, wanted: list[str]) -> dict[str, object]:
    said = session.get(device, [_UPTIME])
    if _UPTIME not in said:
        raise SnmpError("reply_malformed")
    interfaces: list[dict[str, object]] = []
    if wanted:
        names = {str(v): row for row, v in session.table(device, _NAMES).items()}
        rows = {name: names[name] for name in wanted if name in names}
        asked = [f"{c}.{r}" for r in rows.values() for c in (_IN, _OUT, _STATE)]
        answered = session.get(device, asked) if rows else {}
        for name, row in rows.items():
            found: dict[str, object] = {
                "name": name,
                "up": str(answered.get(f"{_STATE}.{row}")) == "1",
            }
            for key, column in (("in_octets", _IN), ("out_octets", _OUT)):
                oid = f"{column}.{row}"
                if oid in answered:
                    found[key] = int(answered[oid])
            interfaces.append(found)
    # up time is counted in hundredths of a second
    return {"uptime_seconds": int(said[_UPTIME]) // 100, "interfaces": interfaces}


_STATUS: Final = {
    "target_refused": QueryStatus.INVALID_QUERY,
    "login_missing": QueryStatus.UNAUTHORIZED_PROVIDER_SESSION,
    "login_unprotected": QueryStatus.UNAUTHORIZED_PROVIDER_SESSION,
    "library_missing": QueryStatus.CONNECTOR_UNAVAILABLE,
    "library_failed": QueryStatus.CONNECTOR_UNAVAILABLE,
    "refused": QueryStatus.UNAUTHORIZED_PROVIDER_SESSION,
    "reply_malformed": QueryStatus.MALFORMED_PROVIDER_RESPONSE,
    "reply_too_large": QueryStatus.MALFORMED_PROVIDER_RESPONSE,
}


@dataclass(frozen=True, slots=True)
class SnmpReads:
    session: Session = field(default_factory=PysnmpSession)
    refuse_ours: Callable[[str], None] = require_not_ours

    def query(self, request: QueryRequest) -> QueryResult:
        payload: Mapping[str, Any] = request.payload
        wanted = [str(name) for name in payload.get("interfaces") or ()]
        if len(wanted) > _MOST_INTERFACES:
            return QueryResult(QueryStatus.INVALID_QUERY)
        try:
            device = _device(request.config, payload, request.secrets, self.refuse_ours)
            seen = read(self.session, device, wanted)
        except SnmpError as exc:
            return QueryResult(_STATUS.get(exc.code, QueryStatus.PROVIDER_UNAVAILABLE))
        return QueryResult(QueryStatus.SUCCEEDED, seen)


@dataclass(frozen=True, slots=True)
class SnmpPlugin:
    manifest: ConnectorManifest = MANIFEST
    historical_manifests: tuple[ConnectorManifest, ...] = ()
    modes: frozenset[ConnectorMode] = frozenset({ConnectorMode.REQUEST})
    reads: SnmpReads = field(default_factory=SnmpReads)
    #: Asked when somebody switches the connection on: how long it has been up.
    test_question: ClassVar[tuple[str, Mapping[str, object]]] = (CAPABILITY, {})

    def request_handler_for(self, capability_id: str) -> RequestHandler:
        self.manifest.require_declares(capability_id)
        return self.reads

    def validate_connection(
        self, *, config: dict[str, object], secrets: dict[str, object]
    ) -> tuple[Diagnostic, ...]:
        if not (config.get("username") or secrets.get(COMMUNITY)):
            return (Diagnostic(ok=False, code="required_material_unavailable"),)
        if config.get("username") and _unprotected(config, secrets):
            return (Diagnostic(ok=False, code="required_material_unavailable"),)
        return ()


PLUGIN: Final = SnmpPlugin()
