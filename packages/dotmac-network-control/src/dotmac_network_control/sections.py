"""The parts of a device that can be wished: how each is read, compared, changed.

Data in, data out: no database and no connection. A part names the one module
that may say what it should be.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final

#: A wished value may never be a password or key: those are kept sealed.
_HIDDEN: Final = (
    "password",
    "passphrase",
    "secret",
    "sharedkey",
    "presharedkey",
    "private",
    "token",
    "authkey",
    "authenticationkey",
    "md5key",
)


class SectionError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class Step:
    """One named change and what is sent for it."""

    capability_id: str
    operation: str
    input: Mapping[str, Any]


def is_hidden(name: str) -> bool:
    lowered = name.lower().replace("_", "").replace("-", "")
    return any(word in lowered for word in _HIDDEN)


def _no_hidden(names: list[str]) -> None:
    for name in names:
        if is_hidden(name):
            raise SectionError(f"{name}: a password or key is not wished here")


def row_field(path: str) -> str:
    """For a router row's sealed value, ``router_row:<resource>:<key>:<field>``:
    the part of the device it belongs to."""
    part, _, field = path.rpartition(":")
    if not (part.startswith("router_row:") and is_hidden(field)):
        raise SectionError("name the row and its password field")
    section_of(part)
    return part


class RouterRow:
    """``router_row:<resource>:<key>``: ``{"values": {...}}`` or
    ``{"absent": true}``. Only the row the app's own mark names."""

    device_type = "routeros"
    writer = "network_control"

    def __init__(self, resource: str, key: str) -> None:
        self.resource, self.key = resource, key

    def check(self, wanted: Mapping[str, Any]) -> None:
        if wanted == {"absent": True}:
            return
        values = wanted.get("values")
        if set(wanted) != {"values"} or not isinstance(values, Mapping) or not values:
            raise SectionError('wished: {"values": {...}} or {"absent": true}')
        _no_hidden(list(values))

    def paths(self, wanted: Mapping[str, Any]) -> set[str]:
        return {f"{self.resource}:{self.key}"}

    def read(self, wanted: Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
        return "router.row.read.v1", {"resource": self.resource, "key": self.key}

    def observed(self, answer: Mapping[str, Any], wanted: Any) -> dict[str, Any]:
        rows = [
            row
            for row in answer.get("rows", ())
            if row.get("ours") and row.get("key") == self.key
        ]
        if len(rows) > 1:
            raise SectionError("two rows carry this mark")
        if not rows:
            return {"absent": True}
        fields = dict(rows[0].get("fields") or {})
        fields.pop(".id", None)
        # never kept, even where the router would show it
        fields = {k: v for k, v in fields.items() if not is_hidden(k)}
        return {"values": fields}

    def differences(
        self, wanted: Mapping[str, Any], seen: Mapping[str, Any]
    ) -> list[str]:
        if "absent" in wanted:
            return [] if "absent" in seen else ["present"]
        held = seen.get("values")
        if held is None:
            return ["absent"]
        return sorted(
            name
            for name, value in wanted["values"].items()
            if str(held.get(name)) != str(value)
        )

    def steps(self, wanted: Mapping[str, Any], seen: Mapping[str, Any]) -> list[Step]:
        held = seen.get("values")
        body: dict[str, Any] = {"resource": self.resource, "key": self.key}
        # ``expect``: the router refuses if the row changed since it was seen.
        body["expect"] = "absent" if held is None else dict(held)
        operation = "row.remove" if "absent" in wanted else "row.ensure"
        if operation == "row.ensure":
            body["values"] = dict(wanted["values"])
        return [Step("router.row.change.v1", operation, body)]


class Parameters:
    """Values of a customer device, one set: internet, home network, Wi-Fi and
    management are one part, never each on its own.
    ``{"parameters": {path: {"value", "type"}}}``."""

    device_type = "acs"

    def __init__(self, writer: str) -> None:
        self.writer = writer

    def check(self, wanted: Mapping[str, Any]) -> None:
        held = wanted.get("parameters")
        if set(wanted) != {"parameters"} or not isinstance(held, Mapping) or not held:
            raise SectionError('wished: {"parameters": {path: {"value", "type"}}}')
        for spec in held.values():
            if not isinstance(spec, Mapping) or set(spec) != {"value", "type"}:
                raise SectionError("each value says its value and type")
        _no_hidden(list(held))

    def paths(self, wanted: Mapping[str, Any]) -> set[str]:
        return set(wanted["parameters"])

    def read(self, wanted: Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
        paths = sorted(wanted["parameters"])
        return "acs.parameter.read.v1", {"paths": paths, "refresh": True}

    def observed(self, answer: Mapping[str, Any], wanted: Any) -> dict[str, Any]:
        if answer.get("hidden"):
            raise SectionError("the device hides a wished value")
        values = answer.get("values") or {}
        return {
            "parameters": {path: held["value"] for path, held in values.items()},
            # stored by the ACS and not fresh from the device
            "stored": answer.get("read_from") != "device",
        }

    def differences(
        self, wanted: Mapping[str, Any], seen: Mapping[str, Any]
    ) -> list[str]:
        held = seen.get("parameters", {})
        return sorted(
            path
            for path, spec in wanted["parameters"].items()
            if path not in held or _text(held[path]) != _text(spec["value"])
        )

    def steps(self, wanted: Mapping[str, Any], seen: Mapping[str, Any]) -> list[Step]:
        held = seen.get("parameters", {})
        differ = self.differences(wanted, seen)
        body = {
            "expect": {path: held.get(path) for path in differ},
            "set": {path: dict(wanted["parameters"][path]) for path in differ},
        }
        return [Step("acs.device.change.v1", "parameters.set", body)]


_PORT: Final = re.compile(r"^\d{1,3}/\d{1,3}/\d{1,3}$")
_SERIAL: Final = re.compile(r"^[A-Z0-9]{8,16}$")
_PROFILES: Final = ("line_profile", "service_profile")
#: The service port that gives a registered device its connection.
_SERVICE: Final = ("vlan", "user_vlan", "traffic_profile")
OLT_WISH: Final = (*_PROFILES, *_SERVICE)


class OltOnt:
    """``olt_ont:<frame/slot/port>:<number>``: one place for a customer device
    on an OLT. ``{"serial", "line_profile", "service_profile", "vlan",
    "user_vlan", "traffic_profile"}`` or ``{"serial", "absent": true}``.
                'wished: "serial" with profiles and service port, or "absent"'
    is never touched.

    The reads don't give a device's profiles back, so those are compared with
    what the OLT last accepted."""

    device_type = "olt"
    writer = "network_control"

    def __init__(self, port: str, ont_id: int) -> None:
        self.port, self.ont_id = port, ont_id

    def check(self, wanted: Mapping[str, Any]) -> None:
        if not _SERIAL.fullmatch(str(wanted.get("serial", ""))):
            raise SectionError("a serial number is 8 to 16 capitals and digits")
        if wanted.get("absent") is True and set(wanted) == {"serial", "absent"}:
            return
        if set(wanted) != {"serial", *OLT_WISH} or not all(
            type(wanted[name]) is int and wanted[name] >= 0 for name in OLT_WISH
        ):
            raise SectionError(
                'wished: "serial" with both profiles and the service port, or "absent"'
            )

    def paths(self, wanted: Mapping[str, Any]) -> set[str]:
        return {f"ont:{self.port}:{self.ont_id}"}

    def read(self, wanted: Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
        return "olt.ont.list.v1", {"port": self.port}

    def observed(self, answer: Mapping[str, Any], wanted: Any) -> dict[str, Any]:
        onts = answer.get("onts") or {}
        if not onts.get("readable"):
            raise SectionError("the port can't be read")
        place = f"{self.port} {self.ont_id}"
        for entry in onts["value"]:
            if entry.get("ref") == place:
                states = ("admin_state", "run_state", "config_state", "match_state")
                return {
                    "serial": str(entry.get("serial", "")).upper(),
                    # as the OLT words them; shown, never compared
                    **{name: entry[name] for name in states if entry.get(name)},
                }
        return {"absent": True}

    def differences(
        self, wanted: Mapping[str, Any], seen: Mapping[str, Any]
    ) -> list[str]:
        there = seen.get("serial")
        if wanted.get("absent"):
            return ["registered"] if there == wanted["serial"] else []
        if there is None:
            return ["not_registered"]
        if there != wanted["serial"]:
            raise SectionError("another device is registered there")
        applied = seen.get("applied") or {}
        return [name for name in OLT_WISH if applied.get(name) != wanted[name]]

    def steps(self, wanted: Mapping[str, Any], seen: Mapping[str, Any]) -> list[Step]:
        body: dict[str, Any] = {"port": self.port, "ont_id": self.ont_id}
        if wanted.get("absent"):
            operation = "ont.remove"
            body["expect"] = {"serial": wanted["serial"]}
        else:
            there = seen.get("serial")
            applied = seen.get("applied") or {}
            # registered from here without a service port: finished, not redone
            half = bool(applied) and "vlan" not in applied
            operation = "ont.add" if there is None or half else "ont.profile"
            if operation == "ont.add":
                body["serial"] = wanted["serial"]
            else:
                body["expect"] = {"serial": there}
            body.update({name: wanted[name] for name in OLT_WISH})
        return [Step("olt.ont.change.v1", operation, body)]


#: Why a login that should be on is not sent.
NO_SPEED: Final = "not sent: no speed is set for this login"
#: The router's rate limit, from its side: upload/download, each above zero,
#: and behind it, where a speed is committed, the long form with that floor.
_PAIR: Final = r"[1-9][0-9]{0,8}k/[1-9][0-9]{0,8}k"
_RATE: Final = re.compile(rf"{_PAIR}( 0/0 0/0 0/0 8 {_PAIR})?")


def speed_of(wanted: Mapping[str, Any]) -> str | None:
    """The wished ``rate_limit``, or ``None`` when there is none or it is not
    both ways above zero."""
    said = str((wanted.get("attributes") or {}).get("rate_limit", ""))
    return said if _RATE.fullmatch(said) else None


def _login_attributes(wanted: Mapping[str, Any]) -> list[dict[str, str]]:
    """Never without a speed: a login server takes none to mean no limit."""
    if speed_of(wanted) is None:
        raise SectionError(NO_SPEED)
    return [
        {"key": key, "value": value}
        for key, said in (wanted.get("attributes") or {}).items()
        for value in (said if isinstance(said, list) else [said])
    ]


#: Not sent with the message page: only the IPv4 rules are checked.
_NOT_ON_THE_PAGE: Final = frozenset(
    (
        "framed_ipv6_prefix",
        "delegated_ipv6_prefix",
        "framed_route",
        "rate_limit",
        "address_list",
    )
)


def _page_attributes(
    wanted: Mapping[str, Any], page: Mapping[str, str]
) -> list[dict[str, str]]:
    """The login's own, less what would reach past the router's block, with the
    checked list and the page's speed."""
    kept = [
        {"key": key, "value": value}
        for key, said in (wanted.get("attributes") or {}).items()
        if key not in _NOT_ON_THE_PAGE
        for value in (said if isinstance(said, list) else [said])
    ]
    return kept + [{"key": key, "value": value} for key, value in page.items()]


class LoginSwitch:
    """``login``: whether one router login may sign in. ``{"login_id",
    "username", "secret_version", "on", "end_session", "decision_ref"}``.

    The sign-in server is not read back, so it is compared with what it last
    accepted. No password is here: the connector fetches it, once, from the
    login's owner under ``decision_ref``."""

    device_type = "radius"
    writer = "network_control"

    _SAID = ("login_id", "username", "secret_version", "on", "end_session")
    ACCEPTED = ("username", "secret_version", "on", "off_as", "page", "attributes")
    _MAY_SAY = frozenset(
        (
            "attributes",
            "unpaid",
            "off_as",
            "page",
            "restart_session",
            "moved",
            # the secret version a login that changed hands waits for
            "changed_hands",
            # and then when the server took it
            "changed_taken",
        )
    )

    def check(self, wanted: Mapping[str, Any]) -> None:
        if set(wanted) - self._MAY_SAY != {*self._SAID, "decision_ref"} or not (
            wanted["username"] and wanted["login_id"]
        ):
            raise SectionError("name the login and whether it is on")
        if type(wanted["on"]) is not bool or type(wanted["end_session"]) is not bool:
            raise SectionError("on and end_session are yes or no")

    def paths(self, wanted: Mapping[str, Any]) -> set[str]:
        return {"login"}

    def read(self, wanted: Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
        return "", {}

    def observed(self, answer: Mapping[str, Any], wanted: Any) -> dict[str, Any]:
        return {}

    def differences(
        self, wanted: Mapping[str, Any], seen: Mapping[str, Any]
    ) -> list[str]:
        applied = seen.get("applied") or {}
        return [name for name in self.ACCEPTED if applied.get(name) != wanted.get(name)]

    def steps(self, wanted: Mapping[str, Any], seen: Mapping[str, Any]) -> list[Step]:
        # off for non-payment: refused, a message page, or nothing held
        form = None if wanted["on"] else wanted.get("off_as")
        policy_code = {"refuse": "reject", "message_page": "captive"}.get(
            str(form), "active"
        )
        page = wanted.get("page") or {}
        if policy_code == "captive" and not (
            page.get("address_list") and page.get("rate_limit")
        ):
            policy_code = "reject"
        body: dict[str, Any] = {
            "username": wanted["username"],
            "desired_state": "enabled"
            if wanted["on"] or policy_code != "active"
            else "suspended",
            "policy_code": policy_code,
            "credential_id": wanted["login_id"],
            "secret_version": wanted["secret_version"],
            "projection_request_ref": wanted["decision_ref"],
        }
        if wanted["on"]:
            body["attributes"] = _login_attributes(wanted)
        elif policy_code == "captive":
            body["attributes"] = _page_attributes(wanted, page)
        applied = seen.get("applied") or {}
        if "secret_version" in applied and (
            applied["secret_version"] != wanted["secret_version"]
        ):
            body["new_password"] = True
        before = applied.get("username")
        if before and before != wanted["username"]:
            body["previous_username"] = before
        if wanted["end_session"] and not wanted["on"]:
            body["end_session"] = True
        return [Step("network.access_projection.v2", "projection.apply", body)]


class SessionEnd:
    """``login_session:<server>/<session>``: one running session of a login that was
    switched off, to be ended. ``{"username", "nas_address", "session_ref"}``."""

    device_type = "radius"
    writer = "network_control"

    ACCEPTED = ("session_ref",)

    def check(self, wanted: Mapping[str, Any]) -> None:
        named = {"username", "nas_address", "session_ref"}
        if set(wanted) - {"restore", "stays_off", "handed_over"} != named or not all(
            wanted.values()
        ):
            raise SectionError("name the login, its session and where it is")

    def paths(self, wanted: Mapping[str, Any]) -> set[str]:
        return {f"session:{wanted['nas_address']}/{wanted['session_ref']}"}

    def read(self, wanted: Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
        return "", {}

    def observed(self, answer: Mapping[str, Any], wanted: Any) -> dict[str, Any]:
        return {}

    def differences(
        self, wanted: Mapping[str, Any], seen: Mapping[str, Any]
    ) -> list[str]:
        applied = seen.get("applied") or {}
        ended = applied.get("session_ref") == wanted["session_ref"]
        return [] if ended else ["running"]

    def steps(self, wanted: Mapping[str, Any], seen: Mapping[str, Any]) -> list[Step]:
        body = {
            "username": wanted["username"],
            "nas_ref": wanted["nas_address"],
            "nas_address": wanted["nas_address"],
            "session_ref": wanted["session_ref"],
        }
        return [Step("network.session_disconnect.v2", "session.end", body)]


def _text(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


Section = RouterRow | Parameters | OltOnt | LoginSwitch | SessionEnd


def section_of(name: str) -> Section:
    head, _, rest = name.partition(":")
    if head == "router_row":
        resource, _, key = rest.partition(":")
        if resource and key:
            return RouterRow(resource, key)
    if head == "olt_ont":
        port, _, number = rest.partition(":")
        if _PORT.fullmatch(port) and number.isdigit() and int(number) <= 999:
            return OltOnt(port, int(number))
    if head == "login_session" and rest:
        return SessionEnd()
    if name == "login":
        return LoginSwitch()
    if name == "configuration":
        return Parameters("pon_access")
    if name == "remote_access":
        return Parameters("remote_access")
    if head == "preset" and rest:
        return Parameters("preset")
    raise SectionError(f"no such part of a device: {name!r}")


def compose_configuration(
    *,
    service: Mapping[str, Any],
    profile: Mapping[str, Any],
    pack: Mapping[str, Any],
    vlan: int | None,
    vlan_paths: str,
) -> dict[str, Any]:
    """What a customer device should be: the service on the device over its
    plan's profile over the settings pack (path to ``{"value", "type"}``).

    D-179: a service's VLAN is always part of it. Where no path is set that
    holds the VLAN, it is refused rather than left out.
    """
    held = {**pack, **profile, **service}
    if vlan is not None:
        paths = [path.strip() for path in vlan_paths.split(",") if path.strip()]
        if not paths:
            raise SectionError("no device value is set to hold the service VLAN")
        for path in paths:
            held[path] = {"value": vlan, "type": "xsd:unsignedInt"}
    return {"parameters": held}


def remote_access_values(
    setting: str, *, opened: bool, until: datetime | None = None
) -> dict[str, Any]:
    """``{"open", "closed", "type"}`` per path; a path said ``{"until": true}``
    takes the end of the access while it is open, on a device that can end it
    itself."""
    if not setting.strip():
        raise SectionError("access from outside is not set up")
    try:
        said = json.loads(setting)
        held: dict[str, Any] = {}
        for path, spec in said.items():
            if spec.get("until") is True:
                if opened and until is not None:
                    end = until if until.tzinfo else until.replace(tzinfo=UTC)
                    value = end.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
                    held[path] = {"value": value, "type": spec["type"]}
                continue
            value = spec["open" if opened else "closed"]
            held[path] = {"value": value, "type": spec["type"]}
        return {"parameters": held}
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise SectionError("the access from outside setting can't be read") from exc
