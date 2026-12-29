"""What travels between two apps: what a module declares, and how each is set.

A module of the app that KEEPS the copy declares each flow it can receive, as a
contribution to :data:`FLOW_POINT`. Nothing else makes a flow: the connection
page lists these and cannot add one. A flow belongs to the connection whose
connector and source application it names, so no connection is named in code.

How a flow runs is settings, one set per connection and flow, stored at the
scope :data:`FLOW_SCOPE_KIND`. A flow is off until a person turns it on.

Import-safe: no engine, no I/O, no web.
"""

from __future__ import annotations

import hashlib
import re
import uuid
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import (
    Ask,
    ContributionError,
    ExtensionPoint,
    active_contributions,
)
from dotmac_kernel.setting_scopes import ScopeKindSpec, SettingScope
from dotmac_kernel.settings_resolver import (
    SettingChangeContext,
    SettingDomain,
    SettingSpec,
    SettingValueType,
    StrictSettingResolutionError,
    StrictSettingResolutionReason,
    register_specs,
    resolve_strict,
    resolve_value,
    resolve_with_source,
    validate_spec_value,
    write_owned,
)
from dotmac_kernel.web_surfaces import LocalizedText

from dotmac_integration.spi import DEFAULT_MAX_LAG_MINUTES

FLOW_SCOPE_KIND: Final = "integration_flow"
_DOMAIN: Final = SettingDomain("integration")
_CODE: Final = re.compile(r"[a-z][a-z0-9_]{0,79}")
#: How far behind the other application's list may be. Defined here, once: the
#: page stores it and the connector is handed it under this name.
MAX_LAG: Final = "max_lag_minutes"
#: A list's longest wait between attempts unless its flow says otherwise.
DEFAULT_MAX_WAIT_SECONDS: Final = 900


@dataclass(frozen=True, slots=True)
class Kept:
    """What is stored of a polled record where not everything that came is.
    ``left_aside`` names the fields that may differ from what came; they are no
    part of what tells a repeat from another record (D-1547)."""

    payload: dict[str, object]
    left_aside: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class FlowSpec:
    """One list of another application that a module here takes in.

    ``apply(db, record)`` saves what one record of the list causes.
    ``record_kinds``: the kinds of record it links or removes. Their lists are
    locked before a page is applied, always in the same order.

    ``connector_key=""``: the list of that name from whichever connector reads
    the capability, so a module names no provider.
    """

    code: str
    label: LocalizedText
    connector_key: str
    capability_id: str
    #: The list's name in the other application; the polling job's key.
    resource: str
    #: "" (the rule): whichever application the connection names, so that one
    #: declaration serves every pair of applications.
    source_application: str
    apply: Callable[[Any, Any], None]
    record_kinds: tuple[str, ...]
    #: At most one connection per sending application carries this list. With
    #: two on, neither is applied.
    one_connection: bool = False
    #: Further capabilities the connection must hold, or the list isn't offered.
    needs: tuple[str, ...] = ()
    #: "Read every", while nobody has saved one for this connection.
    first_interval: int = 60
    #: ``kept(db, tenant_id, payload)``, asked before a polled record is stored;
    #: ``None``: stored as it came. It runs in the save that stores it.
    kept: Callable[[Any, UUID, Mapping[str, object]], Kept | None] | None = None
    #: ``names(payload)``: what a record is called where it is shown as refused or
    #: tried again, its name and number and nothing else of it. "": can't be told.
    names: Callable[[Mapping[str, object]], str] | None = None

    def __post_init__(self) -> None:
        if _CODE.fullmatch(self.code) is None:
            raise ValueError(f"flow code {self.code!r} must be a lowercase name")


class RecordRefused(ValueError):
    """Raised by a flow's ``apply``: its owner doesn't take this record. ``words`` are
    the owner's own sentence, kept with the delivery and shown to people. They say
    nothing the record holds: a reader of the connection may not read its content."""

    def __init__(self, words: str) -> None:
        super().__init__(words)
        self.words = words


class FileNotHere(RuntimeError):
    """A file could not be fetched now; the task is tried again."""


class FileNotAccepted(RuntimeError):
    """A file the module will not keep, for good; ``words`` are written on the
    record."""

    def __init__(self, words: str) -> None:
        super().__init__(words)
        self.words = words


@dataclass(frozen=True, slots=True)
class OfferedFile:
    """A file as the other application's list names it."""

    connection_id: UUID
    resource: str
    record_id: str
    file_id: str
    name: str
    size: int
    sha256: str


@dataclass(frozen=True, slots=True)
class FileTaker:
    """The module's side of the files of a list it takes in
    (``app_feed_file``).

    ``settled(db, tenant_id, file)``: kept already, or refused for good, so
    that a file is taken once by its other id. ``keep(sessions, tenant_id,
    file, content)`` stores it where outsiders' files go
    (``dotmac_files.outsiders.receive``), in its own save that asks
    ``settled`` again under the record's lock; it raises
    :class:`FileNotAccepted`. ``refused(db, tenant_id, file, words)`` writes on
    the record why it isn't there.
    """

    code: str
    settled: Callable[[Any, UUID, OfferedFile], bool]
    keep: Callable[[Any, UUID, OfferedFile, bytes], None]
    refused: Callable[[Any, UUID, OfferedFile, str], None]


@dataclass(frozen=True, slots=True)
class CallbackSpec:
    """What a module here does with an event a provider sends to the app.

    ``apply(db, record)`` saves what one verified event causes, in the save
    that marks it done. A repeated event is recorded once, so it is applied
    once. ``record_kinds`` as for :class:`FlowSpec`.

    ``connector_key=""`` takes the capability's events from whichever provider
    is connected, so a module names no provider.
    """

    code: str
    connector_key: str
    capability_id: str
    apply: Callable[[Any, Any], None]
    record_kinds: tuple[str, ...] = ()
    #: Its notices are still taken in from a paused connection, and applied
    #: when a person says so: money given back, or disputed.
    while_paused: bool = False

    def __post_init__(self) -> None:
        if _CODE.fullmatch(self.code) is None:
            raise ValueError(f"callback code {self.code!r} must be a lowercase name")


CALLBACK_POINT: Final = "integration.callbacks"
CALLBACK_EXTENSION_POINT: Final = ExtensionPoint(
    CALLBACK_POINT, CallbackSpec, key="code", names={"record_kinds": "record"}
)
FILE_TAKERS_POINT: Final = "integration.file_takers"
FILE_TAKERS_EXTENSION_POINT: Final = ExtensionPoint(
    FILE_TAKERS_POINT,
    FileTaker,
    key="code",
    # the file goes to the taker; no page of the integrator shows any of this
    asks=(
        Ask("settled", when="save", shown="nothing"),
        Ask(
            "keep",
            when="job",
            writes=True,
            shown="nothing",
            refusals=(FileNotAccepted,),
        ),
        Ask("refused", when="save", writes=True, shown="nothing"),
    ),
)
FLOW_POINT: Final = "integration.flows"
FLOW_EXTENSION_POINT: Final = ExtensionPoint(
    FLOW_POINT, FlowSpec, key="code", names={"record_kinds": "record"}
)
FLOW_SCOPE: Final = ScopeKindSpec(
    FLOW_SCOPE_KIND, rank=210, description="One flow of one connection."
)


def _spec(
    name: str,
    label: str,
    description: str,
    default: Any,
    low: int | None = None,
    high: int | None = None,
) -> SettingSpec[Any]:
    return SettingSpec(
        domain=_DOMAIN,
        key=f"flow.{name}",
        value_type=SettingValueType("boolean" if low is None else "integer"),
        default=default,
        label=label,
        description=description,
        min_value=low,
        max_value=high,
        owned_by="integration.flow_settings",
        change_in="the connection's page",
    )


#: name -> spec, in the order the page shows them.
FLOW_SETTINGS: Final[Mapping[str, SettingSpec[Any]]] = {
    "enabled": _spec(
        "enabled", "On", "Whether this flow reads from the other application.", False
    ),
    "interval_seconds": _spec(
        "interval_seconds",
        "Read every (seconds)",
        "How often the list is read.",
        60,
        60,
        86400,
    ),
    "batch_limit": _spec(
        "batch_limit",
        "Records per run",
        "The most records one run reads.",
        100,
        1,
        500,
    ),
    "max_retry_wait_seconds": _spec(
        "max_retry_wait_seconds",
        "Longest wait after a failure (seconds)",
        "A failed run is tried again, waiting longer each time up to this.",
        DEFAULT_MAX_WAIT_SECONDS,
        60,
        86400,
    ),
    MAX_LAG: _spec(
        MAX_LAG,
        "Furthest behind allowed (minutes)",
        "How late a successful read may be before the flow counts as behind.",
        DEFAULT_MAX_LAG_MINUTES,
        1,
        10080,
    ),
}
register_specs(list(FLOW_SETTINGS.values()))


class FlowSettingRefused(ValueError):
    """``errors`` maps a setting's name to what is wrong with the value."""

    def __init__(self, errors: Mapping[str, str]) -> None:
        self.errors = dict(errors)
        super().__init__("a flow setting is outside its limits")


#: Which connection sends each channel and kind of message.
SENDERS: Final[SettingSpec[Any]] = SettingSpec(
    domain=SettingDomain("integration"),
    key="message.senders",
    value_type=SettingValueType("json"),
    default={},
    label="Sender of each kind of message",
    description="Which connection sends each channel and kind of message.",
    owned_by="integration.connections",
    change_in="the connection's page",
)
#: The provider's approved template used for a kind of message.
TEMPLATES: Final[SettingSpec[Any]] = SettingSpec(
    domain=SettingDomain("integration"),
    key="message.templates",
    value_type=SettingValueType("json"),
    default={},
    label="Template of each kind of message",
    description="The approved template a connection sends each kind of message in.",
    owned_by="integration.connections",
    change_in="the connection's page",
)
#: 0 keeps the text: erasing has no way back, so it is switched on by choice.
ERASE_AFTER: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("integration"),
    key="message.erase_after_days",
    value_type=SettingValueType("integer"),
    default=0,
    label="Erase message text after (days)",
    description="Erases the address and text of finished messages. 0 keeps them.",
    min_value=0,
    max_value=3650,
)
register_specs([SENDERS, TEMPLATES, ERASE_AFTER])


def declared_flows() -> tuple[FlowSpec, ...]:
    try:
        entries = active_contributions(FLOW_POINT)
    except ContributionError:
        return ()
    return tuple(entry for entry in entries if isinstance(entry, FlowSpec))


def declared_callbacks() -> tuple[CallbackSpec, ...]:
    try:
        entries = active_contributions(CALLBACK_POINT)
    except ContributionError:
        return ()
    return tuple(entry for entry in entries if isinstance(entry, CallbackSpec))


def flows_of(
    connector_key: str,
    config: Mapping[str, object],
    capabilities: Collection[str] = (),
) -> tuple[FlowSpec, ...]:
    """The declared flows one connection carries. ``capabilities``: what is bound
    on it, for a flow of whichever connector reads one of them."""
    return tuple(
        flow
        for flow in declared_flows()
        if (
            flow.connector_key == connector_key
            or (not flow.connector_key and flow.capability_id in capabilities)
        )
        and flow.source_application in ("", config.get("source_application"))
        and all(needed in capabilities for needed in flow.needs)
    )


def flow_scope(tenant_id: UUID, connection_id: UUID, flow_code: str) -> SettingScope:
    return SettingScope(
        kind=FLOW_SCOPE_KIND,
        tenant_id=tenant_id,
        scope_id=uuid.uuid5(connection_id, flow_code),
    )


def flow_settings(
    db: Any, tenant_id: UUID, connection_id: UUID, flow_code: str
) -> dict[str, Any]:
    scope = flow_scope(tenant_id, connection_id, flow_code)
    values = {
        name: resolve_value(db, spec.domain, spec.key, scope=scope)
        for name, spec in FLOW_SETTINGS.items()
    }
    first = _first_interval(db, flow_code, scope)
    if first is not None:
        values["interval_seconds"] = first
    return values


def _first_interval(db: Any, flow_code: str, scope: SettingScope) -> int | None:
    """The list's own "Read every", while nobody has saved one."""
    flow = next((f for f in declared_flows() if f.code == flow_code), None)
    spec = FLOW_SETTINGS["interval_seconds"]
    if flow is None or flow.first_interval == spec.default:
        return None
    _value, source = resolve_with_source(db, spec.domain, spec.key, scope=scope)
    return flow.first_interval if source == "default" else None


def version(settings: Mapping[str, Any]) -> str:
    """What a flow's settings are now; its form carries it."""
    material = "|".join(f"{name}={settings[name]}" for name in FLOW_SETTINGS)
    return hashlib.sha256(material.encode()).hexdigest()


def checked_values(given: Mapping[str, object]) -> dict[str, Any]:
    """Every setting's value, or a refusal naming each that is wrong."""
    values: dict[str, Any] = {}
    errors: dict[str, str] = {}
    for name, spec in FLOW_SETTINGS.items():
        raw = given.get(name)
        limits = f"A whole number from {spec.min_value} to {spec.max_value}"
        if spec.value_type.value == "integer":
            text = str(raw if raw is not None else "").strip()
            if not (text.isascii() and text.isdigit() and len(text) <= 9):
                errors[name] = (
                    f"A whole number from {spec.min_value} to {spec.max_value}"
                )
                continue
            raw = int(text)
        try:
            values[name] = validate_spec_value(spec, raw)
        except Exception:  # the kernel's message names keys, not the field
            errors[name] = limits
    if errors:
        raise FlowSettingRefused(errors)
    return values


def _stored(db: Any, spec: SettingSpec[Any], scope: SettingScope) -> object:
    """What the database holds now, never a cache: a change is judged against
    it. ``None`` for a stored value that is no longer allowed."""
    try:
        return resolve_strict(db, spec, scope=scope)
    except StrictSettingResolutionError as exc:
        if exc.reason is not StrictSettingResolutionReason.INVALID_VALUE:
            raise
        return None


def _refuse_second(
    db: Any, tenant_id: UUID, connection_id: UUID, flow_code: str
) -> None:
    from dotmac_integration.local import second_sender

    if any(f.code == flow_code and f.one_connection for f in declared_flows()):
        other = second_sender(db, tenant_id, connection_id, flow_code)
        if other:
            raise FlowSettingRefused(
                {"enabled": f"Another connection from {other} already reads this list"}
            )


def set_flow_settings(
    db: Any,
    *,
    tenant_id: UUID,
    connection_id: UUID,
    flow_code: str,
    given: Mapping[str, object],
    actor_party_id: UUID,
) -> dict[str, tuple[Any, Any]]:
    """Store what changed, all or nothing, with one audit line. Returns
    ``name -> (before, after)``."""
    from dotmac_integration.operations import record_operation

    values = checked_values(given)
    scope = flow_scope(tenant_id, connection_id, flow_code)
    if values["enabled"]:
        _refuse_second(db, tenant_id, connection_id, flow_code)
    before = {name: _stored(db, FLOW_SETTINGS[name], scope) for name in values}
    first = _first_interval(db, flow_code, scope)
    if first is not None:
        before["interval_seconds"] = first  # what the form showed
    changed = {
        name: (before[name], value)
        for name, value in values.items()
        if before[name] != value
    }
    for name, (_, value) in changed.items():
        write_owned(
            db,
            FLOW_SETTINGS[name],
            value,
            command="integration.flow_settings",
            scope=scope,
            changed_by=SettingChangeContext(actor_party_id=actor_party_id),
            reason="changed on the connection page",
        )
    if changed:
        record_operation(
            db,
            action="flow.changed",
            entity_type="connector_installation",
            entity_id=str(connection_id),
            details={
                "actor": str(actor_party_id),
                "flow": flow_code,
                "changed": {name: list(pair) for name, pair in changed.items()},
            },
            tenant_id=tenant_id,
        )
    return changed
