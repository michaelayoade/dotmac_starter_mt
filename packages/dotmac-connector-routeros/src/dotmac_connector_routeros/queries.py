"""The fixed reads. A field that names a secret never leaves in an answer."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

from dotmac_connector_routeros.blocks import MENUS, active, holders, network, stored
from dotmac_connector_routeros.changes import (
    SESSION_PATH,
    field_values,
    resource_name,
    router_now,
    row_key,
    started_at,
)
from dotmac_connector_routeros.errors import Rejected
from dotmac_connector_routeros.resources import (
    RESOURCES,
    differing,
    is_secret_field,
)
from dotmac_connector_routeros.wire import Row, Wire

_SESSION_FIELDS: Final = (
    ".id",
    "name",
    "service",
    "address",
    "uptime",
    "caller-id",
    "session-id",
)


class QueryInvalid(Exception):
    pass


#: What a row holds that says nothing about what it matches.
_NOT_RULES: Final = frozenset(
    (".id", ".nextid", ".dead", "comment", "bytes", "packets", "dynamic", "invalid")
)


def _clean(row: Row) -> Row:
    return {k: v for k, v in row.items() if not is_secret_field(k)}


def _only(payload: Mapping[str, object], *names: str) -> None:
    if set(payload) - set(names):
        raise QueryInvalid


def _first(wire: Wire, path: str) -> Row:
    rows = wire.rows(path)
    return _clean(rows[0]) if rows else {}


def read_system(wire: Wire, payload: Mapping[str, object]) -> dict[str, object]:
    _only(payload)
    try:
        board = _first(wire, "/system/routerboard")
    except Rejected:
        board = {}
    return {
        "resource": _first(wire, "/system/resource"),
        "routerboard": board,
        "identity": _first(wire, "/system/identity"),
    }


def read_interfaces(wire: Wire, payload: Mapping[str, object]) -> dict[str, object]:
    _only(payload)
    return {"interfaces": [_clean(r) for r in wire.rows("/interface")]}


def read_neighbors(wire: Wire, payload: Mapping[str, object]) -> dict[str, object]:
    _only(payload)
    return {"neighbors": [_clean(r) for r in wire.rows("/ip/neighbor")]}


def read_rate(wire: Wire, payload: Mapping[str, object]) -> dict[str, object]:
    _only(payload, "interface")
    name = payload.get("interface")
    if not isinstance(name, str) or not name or len(name) > 100:
        raise QueryInvalid
    rows = wire.once("/interface/monitor-traffic", {"interface": name, "once": ""})
    return {"rate": _clean(rows[0]) if rows else {}}


def read_sessions(wire: Wire, payload: Mapping[str, object]) -> dict[str, object]:
    _only(payload, "name")
    name = payload.get("name")
    if name is not None and not isinstance(name, str):
        raise QueryInvalid
    found = []
    now = router_now(wire)
    for row in wire.rows(SESSION_PATH, {"name": name} if name else None):
        seen: dict[str, object] = {k: row[k] for k in _SESSION_FIELDS if k in row}
        seen["started"] = started_at(row, now)
        found.append(seen)
    return {"sessions": found}


def find_blocks(
    wire: Wire,
    payload: Mapping[str, object],
    *,
    owner_mark: str,
    block_lists: tuple[str, ...],
    limit: int,
) -> dict[str, object]:
    """Every list of a router that holds an address, by itself or in a range no
    larger than a block may be. A wider range made by hand is not found."""
    _only(payload, "address")
    wanted = network(payload.get("address"), limit)
    ranges = [wanted]
    while ranges[-1].prefixlen > 0 and ranges[-1].supernet().num_addresses <= limit:
        ranges.append(ranges[-1].supernet())
    entries = []
    for one in ranges:
        for row in wire.rows(MENUS[wanted.version], {"address": stored(one)}):
            held = holders(row, owner_mark)
            entries.append(
                {
                    "list": row.get("list", ""),
                    "address": row.get("address", ""),
                    "ours": held is not None,
                    "held_by": held or [],
                    "active": active(row),
                    "disabled": row.get("disabled") == "true",
                    "temporary": row.get("dynamic") == "true" or "timeout" in row,
                    "on_block_list": row.get("list") in block_lists,
                }
            )
    return {"entries": entries}


def read_rows(
    wire: Wire,
    payload: Mapping[str, object],
    secrets: Mapping[str, object],
    owner_mark: str,
) -> dict[str, object]:
    """Rows of one menu; with a key and wished values, the preview of a change."""
    _only(payload, "resource", "key", "values")
    resource = resource_name(payload.get("resource"))
    prefix = f"{owner_mark}:"
    key = None if payload.get("key") is None else row_key(payload.get("key"))
    rows = []
    mine: list[Row] = []
    where = None if key is None else {"comment": prefix + key}
    for row in wire.rows(RESOURCES[resource].path, where):
        comment = row.get("comment", "")
        owned = comment.startswith(prefix)
        mine.append(row)
        left = sorted(set(row) - set(RESOURCES[resource].fields) - _NOT_RULES)
        if row.get("invalid") == "true":  # the router says it does not work
            left.append("invalid")
        rows.append(
            {
                # named, so that no rule is taken to hold less than it does
                **({"left_out": left} if left else {}),
                "key": comment[len(prefix) :] if owned else None,
                "ours": owned,
                "fields": _clean(
                    {
                        k: v
                        for k, v in row.items()
                        if k in RESOURCES[resource].fields or k == ".id"
                    }
                ),
            }
        )
    seen: dict[str, object] = {"rows": rows}
    if "values" in payload:
        if key is None:
            raise QueryInvalid
        wished = field_values(resource, payload["values"], secrets, whole=True)
        seen["would"] = (
            {"action": "add"}
            if not mine
            else {"action": "refuse"}
            if len(mine) > 1
            else {
                "action": "set" if differing(resource, mine[0], wished) else "none",
                "fields": differing(resource, mine[0], wished),
            }
        )
    return seen


__all__ = [
    "QueryInvalid",
    "read_interfaces",
    "read_neighbors",
    "read_rate",
    "read_rows",
    "read_sessions",
    "read_system",
]
