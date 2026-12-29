"""From the record of a network device: watch it, manage it, give it an
address. Each is another module's act, offered while that module runs and only
to somebody who has its right. Nothing is made by itself."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, Final
from uuid import UUID

from dotmac_kernel import record_kind
from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.lists import ActionField, ActionRefused, ListContext
from dotmac_kernel.web_surfaces import LocalizedText

from dotmac_network_inventory.models import Node

#: Targets: ``watch(db, tenant_id, device_ref)``.
WATCH: Final = "network_inventory.device_watch"
#: Targets: ``manage(db, tenant_id, device_ref, kind, connection, address)``.
MANAGE: Final = "network_inventory.device_manage"
#: Targets: ``ranges(db, tenant_id)`` and
#: ``give(db, tenant_id, device_id, range_id, address)``.
ADDRESS: Final = "network_inventory.device_address"


def _word(code: str, said: str) -> LocalizedText:
    return LocalizedText(f"network_inventory.{code}", said)


_NOT_HERE: Final = _word("refused.link_off", "That is not available here")
_REFUSED: Final = _word("refused.link", "It could not be done: check what was entered")


def _other(point: str) -> Any:
    try:
        entries = active_contributions(point)
    except ContributionError:
        return None
    return entries[0].target if entries else None  # type: ignore[attr-defined]


def _offered(point: str, right: str) -> Callable[[ListContext], bool]:
    return lambda ctx: _other(point) is not None and ctx.can(right)


def _device(ctx: ListContext, record_id: UUID) -> Node:
    node = ctx.db.get(Node, record_id)
    if node is None or node.tenant_id != ctx.tenant_id or node.archived_at:
        raise ActionRefused(_NOT_HERE)
    return node


def _act(
    point: str, right: str, do: Callable[[Any, Any, Node, Mapping[str, Any]], None]
) -> Callable[..., None]:
    def press(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
        other = _other(point)
        if other is None or not ctx.can(right):
            raise ActionRefused(_NOT_HERE)
        try:
            do(other, ctx, _device(ctx, record_id), values)
        except ValueError:
            raise ActionRefused(_REFUSED) from None

    return press


def _ranges(ctx: ListContext) -> list[tuple[str, str]]:
    other = _other(ADDRESS)
    return [] if other is None else other.ranges(ctx.db, ctx.tenant_id)


def _connections(ctx: ListContext) -> list[tuple[str, str]]:
    other = _other(MANAGE)
    return [] if other is None else other.connections(ctx.db, ctx.tenant_id)


_KINDS: Final = (
    ("routeros", _word("kind.routeros", "RouterOS")),
    ("olt", _word("kind.olt", "OLT")),
    ("snmp", _word("kind.snmp", "SNMP")),
)
_WATCH_RIGHT: Final = "network_observability.watched_device.change"
_MANAGE_RIGHT: Final = "network_control.device_access.change"
_ADDRESS_RIGHT: Final = "ipam.ip_address.change"

DEVICE_LINKS: Final = (
    record_kind.action(
        "watch",
        _word("action.watch", "Watch"),
        "network_inventory.network_device.change",
        _act(
            WATCH,
            _WATCH_RIGHT,
            lambda other, ctx, node, values: other.watch(
                ctx.db, ctx.tenant_id, node.code
            ),
        ),
        confirm=_word("confirm.watch", "Watch this device?"),
        refusals=(_NOT_HERE, _REFUSED),
        when=_offered(WATCH, _WATCH_RIGHT),
    ),
    record_kind.action(
        "manage",
        _word("action.manage", "Manage"),
        "network_inventory.network_device.change",
        _act(
            MANAGE,
            _MANAGE_RIGHT,
            lambda other, ctx, node, values: other.manage(
                ctx.db,
                ctx.tenant_id,
                node.code,
                str(values["reached_as"]),
                str(values["connection"]),
                str(values.get("address") or ""),
            ),
        ),
        ask=(
            ActionField(
                "reached_as",
                _word("ask.kind", "Reached as"),
                "select",
                True,
                options=_KINDS,
            ),
            ActionField(
                "connection",
                _word("ask.connection", "Connection"),
                "select",
                True,
                options=_connections,
            ),
            ActionField("address", _word("ask.address", "Address"), "text"),
        ),
        confirm=_word("confirm.manage", "Write down how this device is reached?"),
        refusals=(_NOT_HERE, _REFUSED),
        when=_offered(MANAGE, _MANAGE_RIGHT),
    ),
    record_kind.action(
        "give_address",
        _word("action.give_address", "Give an address"),
        "network_inventory.network_device.change",
        _act(
            ADDRESS,
            _ADDRESS_RIGHT,
            lambda other, ctx, node, values: other.give(
                ctx.db,
                ctx.tenant_id,
                node.id,
                UUID(str(values["range"])),
                str(values["address"]),
            ),
        ),
        ask=(
            ActionField(
                "range", _word("ask.range", "Range"), "select", True, options=_ranges
            ),
            ActionField("address", _word("ask.the_address", "Address"), "text", True),
        ),
        confirm=_word("confirm.give_address", "Hold this address for the device?"),
        refusals=(_NOT_HERE, _REFUSED),
        when=_offered(ADDRESS, _ADDRESS_RIGHT),
    ),
)
