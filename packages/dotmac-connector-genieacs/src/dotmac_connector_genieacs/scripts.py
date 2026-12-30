"""The provision script and preset, generated from the owning module's settings.

Nobody writes a script by hand: the settings name parameters, values and the
events that run them, and this renders one deterministic script from that. The
script carries a fingerprint of its own body, so a hand edit (or a script with
no fingerprint at all) is recognised and replaced.

A script holds no password, clear or by reference: the server stores scripts
readably and one script runs for many devices. A password per device needs a
contract through which the server asks the host at the device's session.

Which devices it runs on is composed from typed fields, never free text: the
server stores a condition it cannot read and then serves no device at all.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final

MARK: Final = "// generated: do not edit; fingerprint "
NAME_RE: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
PATH_RE: Final = re.compile(
    r"(?=.{1,256}\Z)[A-Za-z][A-Za-z0-9_-]*(\.[A-Za-z0-9][A-Za-z0-9_-]*)*"
)
_MATCH_RE: Final = re.compile(r"[A-Za-z0-9 ._:+()-]{1,64}")
_TAG_RE: Final = re.compile(r"[A-Za-z0-9_-]{1,64}")
IDENTITY_FIELDS: Final = {
    "manufacturer": "_Manufacturer",
    "oui": "_OUI",
    "product_class": "_ProductClass",
}
_CONDITION_NAMES: Final = {
    "manufacturer": "DeviceID.Manufacturer",
    "oui": "DeviceID.OUI",
    "product_class": "DeviceID.ProductClass",
}
_EVENT_RE: Final = re.compile(r"[0-9M][A-Za-z0-9 ._-]{0,63}")


class SettingsInvalid(ValueError):
    """The settings cannot be turned into a script. Carries a code only."""


@dataclass(frozen=True, slots=True)
class Automation:
    name: str
    script: str
    preset: dict[str, object]
    match: Mapping[str, str]  # empty: stated to be every device
    paths: tuple[str, ...]

    @property
    def query(self) -> dict[str, object]:
        """The same condition as a device query."""
        return {
            "_tags" if k == "tag" else f"_deviceId.{IDENTITY_FIELDS[k]}": v
            for k, v in self.match.items()
        }


def _condition(match: object) -> tuple[dict[str, str], str]:
    """``{"all_devices": true}`` or any of ``manufacturer``, ``oui``,
    ``product_class``, ``tag``, all of which must hold."""
    if not isinstance(match, Mapping) or not match:
        raise SettingsInvalid("condition_missing")
    if dict(match) == {"all_devices": True}:
        return {}, ""
    parts, out = [], {}
    for field in sorted(match):
        value = match[field]
        pattern = _TAG_RE if field == "tag" else _MATCH_RE
        if (
            field not in (*IDENTITY_FIELDS, "tag")
            or not isinstance(value, str)
            or not pattern.fullmatch(value)
        ):
            raise SettingsInvalid("condition_invalid")
        out[field] = value
        parts.append(
            f"Tags.{value} IS NOT NULL"
            if field == "tag"
            else f"{_CONDITION_NAMES[field]} = {json.dumps(value)}"
        )
    return out, " AND ".join(parts)


def typed_value(spec: object, secrets: Mapping[str, object]) -> tuple[object, str]:
    """``{"value": v, "type": t}`` or ``{"secret": reference, "type": t}``.

    The type is stated, never guessed from the path or the value: it differs
    between vendors and is the module's data.
    """
    if not isinstance(spec, Mapping) or not isinstance(spec.get("type"), str):
        raise SettingsInvalid("value_invalid")
    kind = str(spec["type"])
    if not re.fullmatch(r"xsd:[A-Za-z]{1,32}", kind):
        raise SettingsInvalid("value_invalid")
    if set(spec) == {"secret", "type"}:
        value = secrets.get(str(spec["secret"]))
        if not isinstance(value, str) or not value:
            raise SettingsInvalid("secret_missing")
        return value, kind
    if set(spec) != {"value", "type"}:
        raise SettingsInvalid("value_invalid")
    value = spec["value"]
    if type(value) not in (str, int, bool):
        raise SettingsInvalid("value_invalid")
    return value, kind


def render(settings: object) -> Automation:
    """``{"name", "events", "weight", "match", "values"}`` to text. One event:
    the server would require two of them at once."""
    if not isinstance(settings, Mapping) or set(settings) - {
        "name",
        "events",
        "weight",
        "match",
        "values",
    }:
        raise SettingsInvalid("settings_invalid")
    name = settings.get("name")
    values = settings.get("values")
    events = settings.get("events") or ()
    weight = settings.get("weight", 0)
    if (
        not isinstance(name, str)
        or not NAME_RE.fullmatch(name)
        or not isinstance(values, Mapping)
        or not values
        or not isinstance(events, list | tuple)
        or len(events) > 1
        or not all(isinstance(e, str) and _EVENT_RE.fullmatch(e) for e in events)
        or type(weight) is not int
    ):
        raise SettingsInvalid("settings_invalid")
    match, precondition = _condition(settings.get("match"))
    lines = ["const now = Date.now();"]
    for path in sorted(values):
        if not isinstance(path, str) or not PATH_RE.fullmatch(path):
            raise SettingsInvalid("path_invalid")
        spec = values[path]
        if isinstance(spec, Mapping) and "secret" in spec:
            raise SettingsInvalid("password_in_script")
        value, kind = typed_value(spec, {})
        # `json.dumps` output is a valid JavaScript literal, so no value can
        # end the string and become code.
        lines.append(
            f"declare({json.dumps(path)}, {{value: now}}, "
            f"{{value: [{json.dumps(value)}, {json.dumps(kind)}]}});"
        )
    body = "\n".join(lines) + "\n"
    digest = hashlib.sha256(body.encode()).hexdigest()
    preset: dict[str, object] = {
        "weight": weight,
        "precondition": precondition,
        "events": {event: True for event in sorted(events)},
        "configurations": [{"type": "provision", "name": name}],
    }
    return Automation(
        name=name,
        script=f"{MARK}{digest}\n{body}",
        preset=preset,
        match=match,
        paths=tuple(sorted(values)),
    )


def is_generated(script: str) -> bool:
    """True only for an unedited script this renderer produced."""
    head, _, body = script.partition("\n")
    if not head.startswith(MARK):
        return False
    return head[len(MARK) :] == hashlib.sha256(body.encode()).hexdigest()


def preset_matches(found: Mapping[str, object], wished: Mapping[str, object]) -> bool:
    """Compare only the keys we write; the server adds its own."""
    return all(
        (found.get(key) or type(value)()) == value for key, value in wished.items()
    )


__all__ = [
    "IDENTITY_FIELDS",
    "MARK",
    "NAME_RE",
    "PATH_RE",
    "Automation",
    "SettingsInvalid",
    "is_generated",
    "preset_matches",
    "render",
    "typed_value",
]
