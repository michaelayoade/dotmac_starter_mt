"""What routers, OLTs and the ACS can be asked and told: the published contracts.

Data only. The application that composes the integrator declares each one
(``CapabilityContract``) with this module as its owner; a connector claims the
digest. A read takes its question and answers an object. A change takes one
named operation; the connector checks the rest and reads the device back.
"""

from __future__ import annotations

from typing import Any, Final

_TEXT: Final = {"type": "string", "minLength": 1}
_ANY: Final = {"type": "object"}


def _read(required: tuple[str, ...] = (), **properties: Any) -> dict[str, Any]:
    # which device of a shared connection; the integrator refuses unlisted ones
    properties.setdefault("device_address", _TEXT)
    return {
        "type": "object",
        "additionalProperties": False,
        "required": list(required),
        "properties": properties,
    }


def _acs(required: tuple[str, ...] = (), **properties: Any) -> dict[str, Any]:
    schema = _read(required, **properties)
    del schema["properties"]["device_address"]
    return schema


def _change(*operations: str) -> dict[str, Any]:
    return {
        "type": "object",
        "required": ["operation"],
        "properties": {"operation": {"type": "string", "enum": list(operations)}},
    }


def _olt(required: tuple[str, ...] = (), **properties: Any) -> dict[str, Any]:
    urgency = {"type": "string", "enum": ["interactive", "background"]}
    return _read(required, urgency=urgency, **properties)


_NUMBER: Final = {"type": ["integer", "null"], "minimum": 0}
_MAYBE: Final = {"type": ["string", "null"]}


def _object(required: tuple[str, ...], **properties: Any) -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": list(required),
        "properties": properties,
    }


#: One router login on the sign-in server. No password is in it: whoever serves
#: it asks the login's owner once, by ``credential_id``, ``secret_version`` and
#: ``projection_request_ref``.
_PROJECTION: Final = _object(
    ("operation", "username", "desired_state", "credential_id"),
    operation={
        "type": "string",
        "enum": [
            "projection.apply",
            "projection.take_over",
            "projection.give_back",
        ],
    },
    username=_TEXT,
    previous_username=_TEXT,
    desired_state={"type": "string", "enum": ["enabled", "disabled", "suspended"]},
    policy_code=_TEXT,
    credential_id=_TEXT,
    secret_version={"type": "integer"},
    projection_request_ref=_TEXT,
    end_session={"type": "boolean"},
    attributes={"type": "array"},
    expected_fingerprint=_MAYBE,
    new_password={"type": "boolean"},
)
_PROJECTED: Final = {
    "type": "object",
    "required": ["applied_state"],
    "properties": {
        "applied_state": _TEXT,
        "credential_id": _MAYBE,
        "secret_version": _NUMBER,
        "observed_fingerprint": _MAYBE,
        "rows_written": _NUMBER,
        "target_ref": _TEXT,
    },
}
#: One thing the sign-in server saw: a sign-in, or a session's counters.
_SESSION_SEEN: Final = _object(
    ("kind", "subject_ref", "nas_ref", "source_ref", "observed_at", "fingerprint"),
    kind={"type": "string", "enum": ["authentication", "accounting"]},
    subject_ref=_TEXT,
    nas_ref=_TEXT,
    session_ref=_MAYBE,
    #: The sign-in server's own id of the session, where it has one.
    unique_ref=_MAYBE,
    outcome=_MAYBE,
    event_kind=_MAYBE,
    reason_code=_MAYBE,
    input_octets=_NUMBER,
    output_octets=_NUMBER,
    session_seconds=_NUMBER,
    source_ref=_TEXT,
    observed_at=_TEXT,
    #: The session row's own times, where the sign-in server says them.
    started_at=_MAYBE,
    updated_at=_MAYBE,
    stopped_at=_MAYBE,
    #: The sign-in server's clock was off when this was read.
    clock_off={"type": ["boolean", "null"]},
    fingerprint=_TEXT,
)
_END_SESSION: Final = _object(
    ("operation", "username", "nas_address"),
    operation={"type": "string", "enum": ["session.end"]},
    username=_TEXT,
    nas_ref=_TEXT,
    nas_address=_TEXT,
    session_ref=_TEXT,
    framed_ipv4_address=_TEXT,
    coa_port={"type": "integer", "minimum": 1, "maximum": 65535},
)
_ENDED: Final = {
    "type": "object",
    "required": ["disconnect_outcome"],
    "properties": {
        "disconnect_outcome": _TEXT,
        "error_cause": _MAYBE,
        "target_ref": _TEXT,
    },
}

#: capability -> (what it does, what is asked, what is answered)
NETWORK_CAPABILITIES: Final[dict[str, tuple[str, dict[str, Any], dict[str, Any]]]] = {
    "device.snmp.read.v1": (
        "Read a device over SNMP",
        _read(interfaces={"type": "array", "items": _TEXT, "maxItems": 32}),
        _ANY,
    ),
    "router.system.read.v1": ("Read a router's system", _read(), _ANY),
    "router.interface.read.v1": ("Read a router's interfaces", _read(), _ANY),
    "router.interface.rate.v1": (
        "Read one interface's rate",
        _read(("interface",), interface=_TEXT),
        _ANY,
    ),
    "router.session.list.v1": ("List sessions", _read(name=_TEXT), _ANY),
    "router.neighbor.list.v1": ("List neighbours", _read(), _ANY),
    "router.row.read.v1": (
        "Read rows of one setting",
        _read(("resource",), resource=_TEXT, key={}, values={}),
        _ANY,
    ),
    "router.config.export.v1": ("Keep a router's configuration", _read(), _ANY),
    "router.block.find.v1": (
        "Find an address in the block lists",
        _read(("address",), address=_TEXT),
        _ANY,
    ),
    "router.row.change.v1": (
        "Set or remove one row of a setting",
        _change("row.ensure", "row.remove"),
        _ANY,
    ),
    "router.session.end.v1": ("End one session", _change("session.end"), _ANY),
    "router.block.change.v1": (
        "Block or unblock one address",
        _change("block.add", "block.remove"),
        _ANY,
    ),
    "olt.ont.list.v1": ("List the ONTs of a port", _olt(("port",), port={}), _ANY),
    "olt.ont.read.v1": (
        "Read one ONT",
        _olt(("ont",), ont={}, parts={"type": "array", "items": _TEXT}),
        _ANY,
    ),
    "olt.ont.discovered.v1": ("List ONTs not yet set up", _olt(), _ANY),
    "olt.profile.list.v1": (
        "List an OLT's profiles",
        _olt(("kind",), kind={"type": "string", "enum": ["line", "service"]}),
        _ANY,
    ),
    "olt.config.export.v1": ("Keep an OLT's configuration", _olt(), _ANY),
    # Written only for a model a recording proves; none yet.
    "olt.ont.change.v1": (
        "Change a customer device on an OLT",
        _change("ont.add", "ont.profile", "ont.remove", "config.save"),
        _ANY,
    ),
    "acs.device.find.v1": (
        "Find a customer device",
        _acs(serial_number=_TEXT, device=_TEXT),
        _ANY,
    ),
    "acs.device.registered.v1": (
        "List customer devices that called in for the first time",
        _acs(("since",), since=_TEXT),
        _ANY,
    ),
    "acs.parameter.read.v1": (
        "Read values of a customer device",
        _acs(("device",), device=_TEXT, paths={}, refresh={}, wished={}),
        _ANY,
    ),
    "acs.task.read.v1": ("Read waiting tasks", _acs(("device",), device=_TEXT), _ANY),
    "acs.fault.read.v1": ("Read faults", _acs(("device",), device=_TEXT), _ANY),
    "acs.automation.read.v1": ("Read scripts", _acs(settings={}), _ANY),
    "acs.device.change.v1": (
        "Change a customer device",
        _change("parameters.set", "object.add", "object.remove", "device.reboot"),
        _ANY,
    ),
    "acs.device.factory_reset.v1": (
        "Reset a customer device to factory settings",
        _change("device.factory_reset"),
        _ANY,
    ),
    "acs.device.firmware.v1": (
        "Load firmware onto a customer device",
        _change("firmware.download"),
        _ANY,
    ),
    "acs.automation.change.v1": (
        "Put or remove a script",
        _change("automation.put", "automation.remove"),
        _ANY,
    ),
    "network.access_projection.v2": (
        "Put one router login on the sign-in server",
        _PROJECTION,
        _PROJECTED,
    ),
    "network.access_observation.v2": (
        "Read sign-ins and sessions from the sign-in server",
        _object(()),
        _SESSION_SEEN,
    ),
    "network.sign_in_clients.read.v1": (
        "List the equipment the sign-in server accepts",
        _object(()),
        _ANY,
    ),
    "network.session_disconnect.v2": (
        "End one running session",
        _END_SESSION,
        _ENDED,
    ),
}

#: Every capability that changes a piece of equipment: one that takes a named
#: operation. Each passes the send gate.
SENDING_CAPABILITIES: Final = tuple(
    name
    for name, (_, asked, _) in NETWORK_CAPABILITIES.items()
    if "operation" in asked.get("required", ())
)

#: Every capability that changes nothing, written out: a new one is put here or
#: takes an operation, or the application does not start.
READ_CAPABILITIES: Final = (
    "device.snmp.read.v1",
    "router.system.read.v1",
    "router.interface.read.v1",
    "router.interface.rate.v1",
    "router.session.list.v1",
    "router.neighbor.list.v1",
    "router.row.read.v1",
    "router.config.export.v1",
    "router.block.find.v1",
    "olt.ont.list.v1",
    "olt.ont.read.v1",
    "olt.ont.discovered.v1",
    "olt.profile.list.v1",
    "olt.config.export.v1",
    "acs.device.find.v1",
    "acs.device.registered.v1",
    "acs.parameter.read.v1",
    "acs.task.read.v1",
    "acs.fault.read.v1",
    "acs.automation.read.v1",
    "network.access_observation.v2",
    "network.sign_in_clients.read.v1",
)

__all__ = ["NETWORK_CAPABILITIES", "READ_CAPABILITIES", "SENDING_CAPABILITIES"]
