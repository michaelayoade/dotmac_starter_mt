"""Manifest, reads and plugin for the OLT CLI connector (SPI >=1.7).

Reads only. The caller names a typed read and an ONT or port address; it never
supplies a command. One request is one login: take a session slot, open one
shell, run that request's fixed reads, leave.

The session limit needs a lock store shared by every process that can open a
shell on the device, so the host supplies it. Without one every read is refused:
an in-process count would let the device be locked out by its own readers.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Callable, Mapping
from dataclasses import dataclass, fields, is_dataclass
from functools import partial
from hashlib import sha256
from typing import Any, ClassVar, Final, Protocol
from uuid import UUID

from dotmac_device_cli import (
    CliSession,
    Clock,
    ConfigExport,
    DeviceBusy,
    LimiterConfig,
    MonotonicClock,
    Ok,
    OntRef,
    Priority,
    Profile,
    Reason,
    RefError,
    StoreFactory,
    Unreadable,
    Unsupported,
    acquire_slot,
    builtin_registry,
    dialect_for,
    export_config,
    line_profiles,
    list_new_onts,
    list_onts,
    ont_detail,
    ont_optical,
    service_ports,
    service_profiles,
)
from dotmac_integration.device_sessions import lock_store
from dotmac_integration.export_sink import sink
from dotmac_integration.spi import (
    CapabilityDeclaration,
    ConnectorManifest,
    ConnectorMode,
    Diagnostic,
    EgressDeclaration,
    FleetPortRange,
    FleetTargetDeclaration,
    ProvisioningHandler,
    QueryRequest,
    QueryResult,
    QueryStatus,
    RequestHandler,
    SecretBindingDeclaration,
    SpiRange,
    bound_network_targets,
    require_network_target,
)

from dotmac_connector_olt_cli import transport as ssh
from dotmac_connector_olt_cli.provisioning import WRITE_PASSWORD, OltChanges

CONNECTOR_KEY: Final = "olt_cli"
VERSION: Final = "0.1.0a1"
PASSWORD_BINDING: Final = "olt_password"
_NETWORK_KEY: Final = "_network_targets"

LIST_CAPABILITY: Final = "olt.ont.list.v1"
ONT_CAPABILITY: Final = "olt.ont.read.v1"
NEW_CAPABILITY: Final = "olt.ont.discovered.v1"
PROFILE_CAPABILITY: Final = "olt.profile.list.v1"
EXPORT_CAPABILITY: Final = "olt.config.export.v1"
#: The one that writes; the others only read.
CHANGE_CAPABILITY: Final = "olt.ont.change.v1"
CAPABILITIES: Final = (
    LIST_CAPABILITY,
    ONT_CAPABILITY,
    NEW_CAPABILITY,
    PROFILE_CAPABILITY,
    EXPORT_CAPABILITY,
)

_PARTS: Final[Mapping[str, Callable[..., object]]] = {
    "detail": ont_detail,
    "optical": ont_optical,
    "service_ports": service_ports,
}
_PROFILE_KINDS: Final[Mapping[str, Callable[[CliSession], object]]] = {
    "line": line_profiles,
    "service": service_profiles,
}
_PRIORITIES: Final = {
    "interactive": Priority.INTERACTIVE,
    "background": Priority.BACKGROUND,
}

_TEXT: Final = {"type": "string", "minLength": 1}
CONFIG_SCHEMA: Final = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "username",
        "host_key",
        "vendor",
        "model",
        "firmware",
        "limiter_key",
    ],
    "properties": {
        "address": _TEXT,
        "port": {"type": "integer", "minimum": 1, "maximum": 65535, "default": 22},
        "username": _TEXT,
        "write_username": _TEXT,
        "host_key": _TEXT,
        "vendor": _TEXT,
        "model": _TEXT,
        "firmware": _TEXT,
        "limiter_key": _TEXT,
        "session_limit": {"type": "integer", "minimum": 1, "maximum": 8},
        "wait_seconds": {"type": "integer", "minimum": 0, "maximum": 45},
        "connect_timeout_seconds": {"type": "integer", "minimum": 1, "maximum": 60},
    },
}

#: The published contracts this connector claims to implement (ADR-0024 10).
_CONTRACTS: Final = {
    "olt.ont.list.v1": (
        "8daf657e7056b5e8ff97db9184ae89321ea89c0d489453011528f1fffe3f1f46"
    ),
    "olt.ont.read.v1": (
        "ae4ea65ad8554fe7e01e29f0a0245cb32862617e909a518fd222638d2e51b724"
    ),
    "olt.ont.discovered.v1": (
        "ea9247da1e59f50f12db22c3dd0b517b040bc9a63e8db5dff6918a9335776108"
    ),
    "olt.profile.list.v1": (
        "1a7fb55e1b6c7d8d0d755d29ded8d8daa3c660d50d4218ce2430df26651ab848"
    ),
    "olt.config.export.v1": (
        "9f7b271271885aa92790b2fe7be1c1c9f1977947a56ed001ef248e05eac5fdc4"
    ),
    "olt.ont.change.v1": (
        "7d1672ff6e7f65e68017bb9ae3f55a906a936ca106ba797777c4861719e26f00"
    ),
}

MANIFEST: Final = ConnectorManifest(
    connector_key=CONNECTOR_KEY,
    version=VERSION,
    spi_range=SpiRange.parse(">=1.10,<2.0"),
    capabilities=tuple(
        CapabilityDeclaration(
            capability_id=capability_id,
            config_schema=CONFIG_SCHEMA,
            claims_contract_digest=_CONTRACTS[capability_id],
            modes=frozenset(
                {
                    ConnectorMode.PROVISION
                    if capability_id == CHANGE_CAPABILITY
                    else ConnectorMode.REQUEST
                }
            ),
        )
        for capability_id in (*CAPABILITIES, CHANGE_CAPABILITY)
    ),
    secret_bindings=(
        SecretBindingDeclaration(
            name=PASSWORD_BINDING,
            required=True,
            description="Password of the read account on the device.",
        ),
        SecretBindingDeclaration(
            name=WRITE_PASSWORD,
            required=False,
            description="Password of the account that writes; without it none does.",
        ),
    ),
    egress=EgressDeclaration(hosts=()),
    fleet_targets=FleetTargetDeclaration(
        port_ranges=(
            FleetPortRange("tcp", 22, 22),
            FleetPortRange("tcp", 1024, 65535),
        )
    ),
)


class ExportSink(Protocol):
    """The host's sealed store. A configuration export holds the device's
    secrets, so it leaves this connector only through here."""

    def __call__(self, *, installation_id: UUID, content: bytes) -> str:
        """Store the bytes sealed and return a reference to them."""
        ...


class _Refused(Exception):
    def __init__(self, status: QueryStatus) -> None:
        super().__init__(status.value)
        self.status = status


@dataclass(frozen=True, slots=True, repr=False)
class _Device:
    address: str
    port: int
    username: str
    password: str
    host_key: str
    profile: Profile
    limiter_key: str
    session_limit: int | None
    wait_seconds: int
    timeout: int


def _text(config: Mapping[str, object], name: str) -> str:
    value = config.get(name)
    if not isinstance(value, str) or not value.strip():
        raise _Refused(QueryStatus.INVALID_QUERY)
    return value.strip()


def _integer(
    config: Mapping[str, object], name: str, default: int, low: int, high: int
) -> int:
    value = config.get(name, default)
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not low <= value <= high
    ):
        raise _Refused(QueryStatus.INVALID_QUERY)
    return value


def _require_target(
    config: Mapping[str, object], address: str, port: int, *, validating: bool = False
) -> None:
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        raise _Refused(QueryStatus.INVALID_QUERY) from None
    if (
        parsed.is_loopback
        or parsed.is_link_local
        or parsed.is_unspecified
        or parsed.is_multicast
        or parsed.is_reserved
    ):
        raise _Refused(QueryStatus.INVALID_QUERY)
    # The engine validates a revision without its targets; nothing connects then.
    if validating and _NETWORK_KEY not in config:
        return
    # A read's request freezes its config, turning the engine's list of targets
    # into a tuple of read-only mappings, which the SPI reader refuses.
    targets = config.get(_NETWORK_KEY)
    if isinstance(targets, tuple):
        config = {_NETWORK_KEY: [dict(item) for item in targets]}
    try:
        require_network_target(
            bound_network_targets(config), address=address, port=port, protocol="tcp"
        )
    except Exception:
        raise _Refused(QueryStatus.INVALID_QUERY) from None


def _with_device(
    config: Mapping[str, object], payload: Mapping[str, object]
) -> tuple[Mapping[str, object], dict[str, object]]:
    """The device a call names, on a connection shared by a group. A connection
    with an address of its own never takes another."""
    rest = dict(payload)
    if "device_address" not in rest:
        return config, rest
    if config.get("address") is not None:
        raise _Refused(QueryStatus.INVALID_QUERY)
    return {**config, "address": rest.pop("device_address")}, rest


def _device(
    config: Mapping[str, object],
    secrets: Mapping[str, object],
    *,
    validating: bool = False,
) -> _Device:
    # shared by a group: saved with no address, called only with a device
    unnamed = validating and config.get("address") is None
    address = "" if unnamed else _text(config, "address")
    port = _integer(config, "port", 22, 1, 65535)
    if not unnamed:
        _require_target(config, address, port, validating=validating)
    password = secrets.get(PASSWORD_BINDING)
    if not isinstance(password, str) or not password:
        raise _Refused(QueryStatus.UNAUTHORIZED_PROVIDER_SESSION)
    profile = builtin_registry().resolve(
        _text(config, "vendor"), _text(config, "model"), _text(config, "firmware")
    )
    if not isinstance(profile, Profile):  # no profile: never guess a syntax
        raise _Refused(QueryStatus.INVALID_QUERY)
    limit = None
    if config.get("session_limit") is not None:
        limit = _integer(config, "session_limit", 1, 1, 8)
    return _Device(
        address=address,
        port=port,
        username=_text(config, "username"),
        password=password,
        host_key=_text(config, "host_key"),
        profile=profile,
        limiter_key=_text(config, "limiter_key"),
        session_limit=limit,
        wait_seconds=_integer(config, "wait_seconds", 15, 0, 45),
        timeout=_integer(config, "connect_timeout_seconds", 15, 1, 60),
    )


def _plain(value: object) -> object:
    if isinstance(value, OntRef):
        return value.native
    if isinstance(value, tuple):
        return [_plain(item) for item in value]
    if is_dataclass(value) and not isinstance(value, type):
        return {f.name: _plain(getattr(value, f.name)) for f in fields(value)}
    return value


NOT_READABLE: Final = "not_readable"

_STATUS: Final = {
    Reason.CONNECTION_FAILED: QueryStatus.PROVIDER_UNAVAILABLE,
    Reason.PROMPT_TIMEOUT: QueryStatus.TIMEOUT,
    Reason.INSUFFICIENT_PRIVILEGE: QueryStatus.UNAUTHORIZED_PROVIDER_SESSION,
}


def _failure(reason: Reason) -> QueryStatus:
    return _STATUS.get(reason, QueryStatus.MALFORMED_PROVIDER_RESPONSE)


@dataclass(frozen=True, slots=True)
class _Plan:
    """The fixed reads one request makes, chosen before any login."""

    reads: Mapping[str, Callable[[CliSession], object]]


def _address(profile: Profile, value: object, *, port: bool) -> OntRef:
    dialect = dialect_for(profile.dialect)
    if dialect is None or not isinstance(value, str):
        raise _Refused(QueryStatus.INVALID_QUERY)
    try:
        ref = dialect.parse_ref(value)
    except RefError:
        raise _Refused(QueryStatus.INVALID_QUERY) from None
    if ref.is_port is not port:
        raise _Refused(QueryStatus.INVALID_QUERY)
    return ref


def _plan(capability: str, payload: Mapping[str, object], profile: Profile) -> _Plan:
    allowed = {
        LIST_CAPABILITY: {"port"},
        ONT_CAPABILITY: {"ont", "parts"},
        NEW_CAPABILITY: set(),
        PROFILE_CAPABILITY: {"kind"},
        EXPORT_CAPABILITY: set(),
    }.get(capability)
    if allowed is None or set(payload) - allowed - {"urgency"}:
        raise _Refused(QueryStatus.INVALID_QUERY)
    if capability == LIST_CAPABILITY:
        port = _address(profile, payload.get("port"), port=True)
        return _Plan({"onts": lambda s: list_onts(s, port)})
    if capability == EXPORT_CAPABILITY:
        return _Plan({"config": export_config})
    if capability == NEW_CAPABILITY:
        return _Plan({"onts": list_new_onts})
    if capability == PROFILE_CAPABILITY:
        read = _PROFILE_KINDS.get(str(payload.get("kind")))
        if read is None:
            raise _Refused(QueryStatus.INVALID_QUERY)
        return _Plan({"profiles": read})
    ont = _address(profile, payload.get("ont"), port=False)
    parts = payload.get("parts", ("detail",))
    if (
        not isinstance(parts, list | tuple)
        or not parts
        or len(set(map(str, parts))) != len(parts)
        or any(part not in _PARTS for part in parts)
    ):
        raise _Refused(QueryStatus.INVALID_QUERY)
    return _Plan({str(p): partial(_PARTS[str(p)], ont=ont) for p in parts})


class OltReads:
    def __init__(
        self,
        store_factory: StoreFactory | None,
        opener: ssh.Opener,
        clock: Clock,
        export_sink: ExportSink | None,
    ) -> None:
        self._sink = export_sink
        self._store_factory = store_factory
        self._open = opener
        self._clock = clock

    def query(self, request: QueryRequest) -> QueryResult:
        try:
            config, payload = _with_device(request.config, request.payload)
            device = _device(config, request.secrets)
            priority = _PRIORITIES.get(str(payload.get("urgency", "interactive")))
            if priority is None:
                raise _Refused(QueryStatus.INVALID_QUERY)
            plan = _plan(request.capability_id, payload, device.profile)
            if self._store_factory is None:
                raise _Refused(QueryStatus.PROVIDER_UNAVAILABLE)
            exporting = request.capability_id == EXPORT_CAPABILITY
            if exporting and self._sink is None:  # nowhere safe to put it
                raise _Refused(QueryStatus.PROVIDER_UNAVAILABLE)
            result = self._run(device, plan, priority)
            if not exporting or result.status is not QueryStatus.SUCCEEDED:
                return result
            return self._stored(request.installation_id, result)
        except _Refused as refused:
            return QueryResult(refused.status)
        except DeviceBusy:
            return QueryResult(QueryStatus.BUSY)

    def device(
        self,
        config: Mapping[str, object],
        secrets: Mapping[str, object],
        payload: Mapping[str, object],
    ) -> _Device | None:
        """The device a change names, or ``None``."""
        named = {key: payload[key] for key in ("device_address",) if key in payload}
        try:
            config, _ = _with_device(config, named)
            return _device(config, secrets)
        except _Refused:
            return None

    def with_session(
        self,
        device: _Device,
        username: str,
        password: str,
        work: Callable[[CliSession], object],
    ) -> Any:
        """``work`` in one session of another account, or ``None`` where none
        could be had. One lease of the device, as for a read."""
        if self._store_factory is None:
            return None
        limits = device.profile.limits
        limit = LimiterConfig.limit_for(limits, device.session_limit)
        with acquire_slot(
            self._store_factory,
            device_key=device.limiter_key,
            limit=limit,
            reserved=LimiterConfig.reserved_for(limits, limit),
            priority=Priority.BACKGROUND,
            wait_seconds=0,
            clock=self._clock,
        ):
            try:
                channel, close = self._open(
                    address=device.address,
                    port=device.port,
                    username=username,
                    password=password,
                    host_key=device.host_key,
                    profile=device.profile,
                    timeout=device.timeout,
                )
            except ssh.TransportError:
                return None
            try:
                session = CliSession.attach(channel, device.profile, clock=self._clock)
                if isinstance(session.prepare(), Unreadable):
                    return None
                done = work(session)
                session.logout()
                return done
            finally:
                close()
                self._clock.sleep(limits.release_grace_seconds)

    def _stored(self, installation_id: UUID, result: QueryResult) -> QueryResult:
        """Hand the export to the sealed store; answer with its receipt only."""
        assert result.observation is not None and self._sink is not None
        content = str(result.observation["content"]).encode("utf-8")
        try:
            reference = self._sink(installation_id=installation_id, content=content)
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

    def _run(self, device: _Device, plan: _Plan, priority: Priority) -> QueryResult:
        limits = device.profile.limits
        limit = LimiterConfig.limit_for(limits, device.session_limit)
        wait = 0 if priority is Priority.BACKGROUND else device.wait_seconds
        with acquire_slot(
            self._store_factory,
            device_key=device.limiter_key,
            limit=limit,
            reserved=LimiterConfig.reserved_for(limits, limit),
            priority=priority,
            wait_seconds=wait,
            clock=self._clock,
        ):
            try:
                channel, close = self._open(
                    address=device.address,
                    port=device.port,
                    username=device.username,
                    password=device.password,
                    host_key=device.host_key,
                    profile=device.profile,
                    timeout=device.timeout,
                )
            except ssh.TransportError as exc:
                return QueryResult(
                    {
                        ssh.LOGIN_REFUSED: QueryStatus.UNAUTHORIZED_PROVIDER_SESSION,
                        ssh.HOST_KEY_REFUSED: QueryStatus.UNAUTHORIZED_PROVIDER_SESSION,
                        ssh.TIMED_OUT: QueryStatus.TIMEOUT,
                    }.get(exc.code, QueryStatus.PROVIDER_UNAVAILABLE)
                )
            try:
                return self._read(device.profile, channel, plan)
            except (OSError, EOFError):
                return QueryResult(QueryStatus.PROVIDER_UNAVAILABLE)
            finally:
                close()
                # Let the device free the session before the slot is given away.
                self._clock.sleep(limits.release_grace_seconds)

    def _read(self, profile: Profile, channel, plan: _Plan) -> QueryResult:
        session = CliSession.attach(channel, profile, clock=self._clock)
        prepared = session.prepare()
        if isinstance(prepared, Unreadable):
            return QueryResult(_failure(prepared.reason))
        observation: dict[str, object] = {}
        failures: list[QueryStatus] = []
        absent = False
        for name, read in plan.reads.items():
            outcome = read(session)
            if isinstance(outcome, Ok) and isinstance(outcome.value, ConfigExport):
                session.logout()
                # Internal to this class: `query` replaces it with a receipt.
                return QueryResult(
                    QueryStatus.SUCCEEDED, {"content": outcome.value.text}
                )
            if isinstance(outcome, Ok):
                value = outcome.value
                if type(value).__name__ == "OntAbsent":
                    absent = True
                elif type(value).__name__ == "OntInventory":
                    value = value.entries
                seen = _plain(value)
                if isinstance(seen, dict) and type(value).__name__ == "OpticalLevels":
                    # never none, never zero
                    seen = {
                        k: NOT_READABLE if v is None else v for k, v in seen.items()
                    }
                observation[name] = {"readable": True, "value": seen}
            elif isinstance(outcome, Unsupported):
                failures.append(QueryStatus.INVALID_QUERY)
                observation[name] = {"readable": False, "reason": "unsupported"}
            elif isinstance(outcome, Unreadable):
                failures.append(_failure(outcome.reason))
                observation[name] = {"readable": False, "reason": outcome.reason.value}
            else:
                raise TypeError(type(outcome).__name__)
        session.logout()
        if absent:
            return QueryResult(QueryStatus.NOT_FOUND)
        if len(failures) == len(plan.reads):  # nothing at all could be read
            return QueryResult(failures[0])
        return QueryResult(QueryStatus.SUCCEEDED, observation)


#: What each fixed read answers. The engine drops the rest.
_ANSWER_FIELDS: Final = {
    LIST_CAPABILITY: frozenset({"onts"}),
    ONT_CAPABILITY: frozenset(_PARTS),
    NEW_CAPABILITY: frozenset({"onts"}),
    PROFILE_CAPABILITY: frozenset({"profiles"}),
    EXPORT_CAPABILITY: frozenset({"reference", "sha256", "bytes", "lines"}),
    CHANGE_CAPABILITY: frozenset(),
}


class OltCliPlugin:
    """``store_factory`` gives one lock store per session lease; the host owns it."""

    manifest: ConnectorManifest = MANIFEST
    historical_manifests: tuple[ConnectorManifest, ...] = ()
    answer_fields: ClassVar[Mapping[str, frozenset[str]]] = _ANSWER_FIELDS
    modes: frozenset[ConnectorMode] = frozenset(
        {ConnectorMode.REQUEST, ConnectorMode.PROVISION}
    )
    test_question: ClassVar[tuple[str, Mapping[str, object]]] = (NEW_CAPABILITY, {})

    def __init__(
        self,
        store_factory: StoreFactory | None = None,
        *,
        opener: ssh.Opener = ssh.open_shell,
        clock: Clock | None = None,
        export_sink: ExportSink | None = None,
    ) -> None:
        self._reads = OltReads(
            store_factory, opener, clock or MonotonicClock(), export_sink
        )

    def request_handler_for(self, capability_id: str) -> RequestHandler:
        self.manifest.require_declares(capability_id)
        return self._reads

    def provisioning_handler_for(self, capability_id: str) -> ProvisioningHandler:
        self.manifest.require_declares(capability_id)
        return OltChanges(self._reads)

    def validate_connection(
        self, *, config: dict[str, object], secrets: dict[str, object]
    ) -> tuple[Diagnostic, ...]:
        """Shape, target and login presence only: no I/O."""
        try:
            _device(config, secrets, validating=True)
        except _Refused as refused:
            return (Diagnostic(ok=False, code=refused.status.value),)
        return (Diagnostic(ok=True, code="configuration_valid"),)


PLUGIN: Final = OltCliPlugin(store_factory=lock_store, export_sink=sink)
