"""The fixed reads. Each is one typed observation; none changes a device."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any, Final

from dotmac_connector_genieacs.client import AcsClient
from dotmac_connector_genieacs.operations import (
    automation_state,
    confirmed,
    device_ref,
    devices_matching,
    node,
    path_of,
    same,
    value_of,
)
from dotmac_connector_genieacs.scripts import render, typed_value

_DEVICE_FIELDS: Final = (
    "_id",
    "_deviceId",
    "_lastInform",
    "_lastBoot",
    "_lastBootstrap",
)


class QueryInvalid(ValueError):
    """The payload is not one of the typed reads."""


class DeviceUnknown(LookupError):
    """The server does not know the device."""


def _keys(payload: Mapping[str, object], allowed: set[str]) -> None:
    if set(payload) - allowed:
        raise QueryInvalid("payload")


def _summary(found: Mapping[str, Any]) -> dict[str, object]:
    identity = found.get("_deviceId") or {}
    return {
        "device": found.get("_id"),
        "manufacturer": identity.get("_Manufacturer"),
        "oui": identity.get("_OUI"),
        "product_class": identity.get("_ProductClass"),
        "serial_number": identity.get("_SerialNumber"),
        "last_inform": found.get("_lastInform"),
        "last_boot": found.get("_lastBoot"),
        "last_bootstrap": found.get("_lastBootstrap"),
    }


def find_device(client: AcsClient, payload: Mapping[str, object]) -> dict[str, object]:
    """``{"serial_number"}`` or ``{"device"}``. Matches exactly, never by suffix."""
    _keys(payload, {"serial_number", "device"})
    if len(payload) != 1:
        raise QueryInvalid("payload")
    if "device" in payload:
        found = client.device(device_ref(payload["device"]), _DEVICE_FIELDS)
        rows = [] if found is None else [found]
    else:
        rows = client.devices_by_serial(
            device_ref(payload["serial_number"]), _DEVICE_FIELDS
        )
    return {"devices": [_summary(row) for row in rows]}


#: How many first call-ins one read gives; the next read goes on from there.
_REGISTERED_AT_MOST: Final = 200


def registered_devices(
    client: AcsClient, payload: Mapping[str, object]
) -> dict[str, object]:
    """``{"since": moment}``: devices that first called in since then."""
    _keys(payload, {"since"})
    since = payload.get("since")
    try:
        datetime.fromisoformat(str(since))
    except ValueError:
        raise QueryInvalid("payload") from None
    rows = client.registered_since(
        str(since), _REGISTERED_AT_MOST, (*_DEVICE_FIELDS, "_registered")
    )
    return {
        "devices": [
            {**_summary(row), "registered": row.get("_registered")} for row in rows
        ],
        "more": len(rows) >= _REGISTERED_AT_MOST,
    }


def read_parameters(
    client: AcsClient, payload: Mapping[str, object], secrets: Mapping[str, object]
) -> dict[str, object]:
    """``{"device", "paths": [...], "refresh": bool, "wished": {path: typed}}``.

    ``wished`` gives the preview of a change: current against wished, without
    sending anything. Passwords and keys are never returned.
    """
    _keys(payload, {"device", "paths", "refresh", "wished"})
    device = device_ref(payload.get("device"))
    paths = payload.get("paths") or ()
    wished = payload.get("wished") or {}
    if not isinstance(paths, list | tuple) or not isinstance(wished, Mapping):
        raise QueryInvalid("payload")
    names = sorted({path_of(p) for p in paths} | {path_of(p) for p in wished})
    if not names:
        raise QueryInvalid("payload")
    if not all(isinstance(spec, Mapping) for spec in wished.values()):
        raise QueryInvalid("payload")
    hidden = {
        p
        for p in names
        if client.config.hides(p) or (p in wished and "secret" in wished[p])
    }
    if client.device(device, ["_id"]) is None:
        raise DeviceUnknown()
    answered = False
    if payload.get("refresh"):
        readable = [p for p in names if p not in hidden]
        answered = bool(readable) and confirmed(client, device, readable)[0] is not None
    found = client.device(device, ["_id", *names])
    if found is None:
        raise DeviceUnknown()
    values: dict[str, object] = {}
    missing: list[str] = []
    changes: list[dict[str, object]] = []
    for path in names:
        entry = node(found, path)
        if entry is None or "_value" not in entry:
            missing.append(path)
        elif path not in hidden:
            values[path] = {
                "value": entry.get("_value"),
                "type": entry.get("_type"),
                "read_at": entry.get("_timestamp"),
            }
        if path in wished:
            if path in hidden:
                changes.append({"path": path, "hidden": True})
                continue
            value, kind = typed_value(wished[path], secrets)
            current = value_of(found, path)
            changes.append(
                {
                    "path": path,
                    "current": current,
                    "wished": value,
                    "differs": not same(current, value, kind),
                }
            )
    return {
        "values": values,
        "missing": missing,
        "hidden": sorted(hidden),
        "changes": changes,
        "read_from": "device" if answered else "stored",
    }


def read_tasks(client: AcsClient, payload: Mapping[str, object]) -> dict[str, object]:
    """Waiting tasks: what and which parameters, never the values."""
    _keys(payload, {"device"})
    rows = client.tasks(device_ref(payload.get("device")))
    return {
        "tasks": [
            {
                "task": row.get("_id"),
                "name": row.get("name"),
                "parameters": [item[0] for item in row.get("parameterValues") or []]
                or list(row.get("parameterNames") or []),
                "object": row.get("objectName"),
                "since": row.get("timestamp"),
            }
            for row in rows
        ]
    }


def read_faults(client: AcsClient, payload: Mapping[str, object]) -> dict[str, object]:
    """Codes only: fault messages can quote the device's own identifiers."""
    _keys(payload, {"device"})
    rows = client.faults(device_ref(payload.get("device")))
    return {
        "faults": [
            {
                "channel": str(row.get("channel", "")),
                "code": str(row.get("code", "")),
                "since": row.get("timestamp"),
                "retries": row.get("retries"),
            }
            for row in rows
        ]
    }


def read_automation(
    client: AcsClient, payload: Mapping[str, object]
) -> dict[str, object]:
    """``{"settings"}``: whether the server holds what the settings generate, and
    how many devices the condition hits."""
    _keys(payload, {"settings"})
    wished = render(payload.get("settings"))
    count = len(devices_matching(client, wished))
    return {
        "name": wished.name,
        "state": automation_state(client, wished),
        "devices": count,
        "needs_confirmation": count > client.config.automation_device_limit,
        # A write is not staged: the first matching device to connect runs it.
        "writes_run_at_once": True,
    }


__all__ = [
    "DeviceUnknown",
    "QueryInvalid",
    "find_device",
    "read_automation",
    "read_faults",
    "read_parameters",
    "read_tasks",
]
