"""Address ranges and addresses.

Said beside the tables that exist (``doctype.existing``): lists and record
pages come from here. Records are made and changed by this module's commands,
a form, the API or an import writes them only through them.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any, Final
from uuid import UUID

from dotmac_kernel import record_kind
from dotmac_kernel.audit_columns import audited
from dotmac_kernel.dataset_query import among, computed
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    existing,
    flag,
    kept,
    kind,
    link,
    moment,
    none,
    reference,
    removed_only,
    text,
    whole,
)
from dotmac_kernel.doctype_resource import resource
from dotmac_kernel.lists import ActionField, ActionRefused, FilterSpec, ListContext
from dotmac_kernel.records import RelationSpec
from dotmac_kernel.viewer_rights import rights_where_installed
from sqlalchemy import select

from dotmac_ipam import acts, pools
from dotmac_ipam.contracts import (
    AddressFamily,
    CreatePool,
    PoolPurpose,
    ReserveAddress,
    UpdatePool,
)
from dotmac_ipam.differences import REPAIR
from dotmac_ipam.errors import IpamError
from dotmac_ipam.fullness import fullness
from dotmac_ipam.models import (
    IpDifference,
    IpPool,
    IPv4Address,
    IPv6Address,
    Ipv6DelegatedPrefix,
    SubscriberAdditionalRoute,
)

_SHOWN: Final = Use.LIST | Use.PAGE
_NAMED: Final = _SHOWN | Use.SEARCH
_PICKED: Final = _SHOWN | Use.FILTER
_PAGE: Final = Use.PAGE
_MADE: Final = Use.CREATE
_EDIT: Final = Use.CREATE | Use.CHANGE

# These modules keep their own event tables; no second history.
audited(record=False)(IpPool)
audited(record=False)(IPv4Address)
audited(record=False)(IPv6Address)
audited(record=False)(Ipv6DelegatedPrefix)
audited(record=False)(SubscriberAdditionalRoute)
existing(
    SubscriberAdditionalRoute,
    kind(
        "routed_block",
        "Routed block",
        read="ipam.routed_block.read",
        change="ipam.routed_block.change",
        lifecycle=none("routed or ended"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="cidr",
        plural="Routed blocks",
        ends="is_active",
        never_from_file=(
            "It is sent to the customer's login at once: added on the address page."
        ),
    ),
    forms=True,
    cidr=text("Block", 64, uses=_NAMED | _MADE),
    metric=whole("Metric", uses=_PAGE | _MADE),
    is_active=flag("Active", True, uses=_PICKED),
)
existing(
    IpDifference,
    kind(
        "address_difference",
        "Address difference",
        read="ipam.address_difference.read",
        change="ipam.address_difference.change",
        ends=removed_only("what it found is no longer so"),
        lifecycle=none("found by the look"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="kind",
        plural="Address differences",
    ),
    kind=text("What is wrong", 60, uses=_PICKED),
    detail=text("Where", 200, uses=_NAMED),
    repair=text("What Repair does", 200, uses=_SHOWN),
    found_at=moment("Since", uses=_PICKED | Use.SORT),
)
existing(
    IpPool,
    kind(
        "ip_range",
        "Address range",
        read="ipam.ip_range.read",
        change="ipam.ip_range.change",
        lifecycle=none("active or not"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
        plural="Address ranges",
        ends="is_active",
    ),
    forms=True,
    name=text("Name", 120, uses=_NAMED | _EDIT),
    cidr=text("Range", 64, uses=_NAMED | _MADE),
    purpose=text("Purpose", 20, uses=_PICKED | _EDIT),
    ip_version=text("Family", 8, uses=_PICKED | _MADE),
    gateway=text("Gateway", 64, uses=_PAGE | _EDIT),
    site_ref=reference(
        "Site",
        why="a network site of the inventory module, which this one does not need",
        of="network_inventory.network_site",
        uses=_PICKED | _EDIT,
    ),
    is_active=flag("Active", True, uses=_PICKED | Use.CHANGE),
    notes=text("Notes", uses=_PAGE | _EDIT),
)

existing(
    IPv4Address,
    kind(
        "ip_address",
        "IP address",
        read="ipam.ip_address.read",
        change="ipam.ip_address.change",
        lifecycle=none("given and released by the allocator"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="address",
        plural="IP addresses",
        ends=kept("Released, never removed."),
    ),
    forms=True,
    address=text("Address", 15, uses=_NAMED | _MADE),
    pool_id=link("ip_range", "Range", uses=_PICKED | _MADE),
    is_reserved=flag("Reserved", False, uses=_PICKED),
    held_until=moment("Held for a move until", uses=_PICKED),
    allocation_type=text("Given as", 20, uses=_PICKED),
    notes=text("Notes", uses=_PAGE | _EDIT),
)

existing(
    IPv6Address,
    kind(
        "ipv6_address",
        "IPv6 address",
        read="ipam.ipv6_address.read",
        change="ipam.ipv6_address.change",
        lifecycle=none("given and released by the allocator"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="address",
        plural="IPv6 addresses",
        ends=kept("Released, never removed."),
    ),
    address=text("Address", 64, uses=_NAMED),
    pool_id=link("ip_range", "Range", uses=_PICKED),
    is_reserved=flag("Reserved", False, uses=_PICKED),
    notes=text("Notes", uses=_PAGE),
)


existing(
    Ipv6DelegatedPrefix,
    kind(
        "delegated_range",
        "Delegated IPv6 range",
        read="ipam.delegated_range.read",
        change="ipam.delegated_range.change",
        lifecycle=none("given and released by the allocator"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="prefix",
        plural="Delegated IPv6 ranges",
        ends=kept("Released, never removed."),
    ),
    prefix=text("Range", 64, uses=_NAMED),
    prefix_length=whole("Length", uses=_PAGE),
    pool_id=link("ip_range", "From", uses=_PICKED),
    state=text("State", 16, uses=_PICKED),
    held_until=moment("Held for a move until", uses=_PICKED),
)


#: What a range can be refused for, in the words the form shows.
_RANGE_REFUSALS: Final = {
    "ipam.site_required": acts.NEEDS_SITE,
    "ipam.site_immutable": acts.SITE_KEPT,
    "ipam.pool_overlap": acts.OVERLAPS,
}


@contextmanager
def _said() -> Iterator[None]:
    try:
        yield
    except IpamError as exc:
        if said := _RANGE_REFUSALS.get(exc.code):
            raise ActionRefused(said) from None
        raise


def _make_range(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    command = CreatePool(
        name=values["name"],
        cidr=values["cidr"],
        purpose=PoolPurpose(values["purpose"]),
        ip_version=AddressFamily(values.get("ip_version") or AddressFamily.IPV4),
        gateway=values.get("gateway"),
        notes=values.get("notes"),
        pool_id=record_id,
        site_ref=values.get("site_ref"),
    )
    with _said():
        made = pools.create_pool(ctx.db, tenant_id=ctx.tenant_id, command=command)
    return made.id


def _change_range(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    asked = dict(values)
    if purpose := asked.pop("purpose", None):
        asked["purpose"] = PoolPurpose(purpose)
    command = UpdatePool(pool_id=record_id, **asked)
    with _said():
        pools.update_pool(ctx.db, tenant_id=ctx.tenant_id, command=command)


def _hold_address(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    """Making an address by hand reserves it, with the range locked."""
    command = ReserveAddress(
        pool_id=values["pool_id"],
        address=values["address"],
        notes=values.get("notes"),
    )
    return pools.reserve_address(ctx.db, tenant_id=ctx.tenant_id, command=command).id


def _note_address(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    pools.note_address(
        ctx.db,
        tenant_id=ctx.tenant_id,
        address_id=record_id,
        notes=values.get("notes"),
    )


def _of_range(model: type) -> dict[str, Any]:
    """The list narrowed to one range's: what its page asks for."""

    def ids(scope: Any, value: str) -> Any:
        return select(model.id).where(  # type: ignore[attr-defined]
            model.tenant_id == scope.tenant_id,  # type: ignore[attr-defined]
            model.pool_id == UUID(value),  # type: ignore[attr-defined]
        )

    return {
        "saved_filters": (among("of_range", ids),),
        "filter_words": (
            FilterSpec(
                "of_range",
                acts.word("filter.of_range", "Range"),
                common=False,
                record="ip_range",
            ),
        ),
    }


def _holder_question() -> ActionField:
    return ActionField(
        "holder",
        acts.word("ask.holder", "Give to"),
        "select",
        required=True,
        options=acts.holders,
    )


def _someone_can_hold(ctx: ListContext) -> bool:
    return bool(acts.holders(ctx))


IP_RANGE: Final = resource(
    IpPool,
    create=_make_range,
    asks_rights=rights_where_installed("services.service.read"),
    change=_change_range,
    refusals=tuple(_RANGE_REFUSALS.values()),
    actions=(
        record_kind.action(
            "give_next",
            acts.word("action.give_next", "Give the next free address"),
            acts.CHANGE,
            acts.give_next,
            ask=(_holder_question(),),
            refusals=(acts.FULL, acts.HAS_ONE, acts.NOT_FREE),
            when=_someone_can_hold,
        ),
    ),
    computed=(computed("fullness", "In use", fullness),),
)
IP_ADDRESS: Final = resource(
    IPv4Address,
    create=_hold_address,
    asks_rights=rights_where_installed("services.service.read"),
    change=_note_address,
    **_of_range(IPv4Address),
    actions=(
        record_kind.action(
            "give",
            acts.word("action.give", "Give this address"),
            acts.CHANGE,
            acts.give_this,
            ask=(_holder_question(),),
            refusals=(acts.HAS_ONE, acts.FULL, acts.NOT_FREE),
            when=_someone_can_hold,
        ),
        record_kind.action(
            "take_back",
            acts.word("action.take_back", "Take back"),
            acts.CHANGE,
            acts.take_back,
            ask=(
                ActionField(
                    "why",
                    acts.word("ask.why", "Reason"),
                    required=True,
                    max_length=200,
                ),
            ),
            refusals=(acts.NOT_GIVEN, acts.NOT_FREE, acts.FULL),
        ),
    ),
)
IPV6_ADDRESS: Final = resource(IPv6Address)
DELEGATED_RANGE: Final = resource(Ipv6DelegatedPrefix, **_of_range(Ipv6DelegatedPrefix))
ROUTED_BLOCK: Final = resource(
    SubscriberAdditionalRoute,
    create=acts.route_block,
    asks_rights=rights_where_installed("services.service.read"),
    changes=False,
    ask=(_holder_question(),),
    computed=(computed("service", "Service", acts.holder_names),),
    actions=(
        record_kind.action(
            "end",
            acts.word("action.end_block", "Stop routing it"),
            "ipam.routed_block.change",
            acts.end_block,
            refusals=(acts.NO_BLOCK,),
            confirm=acts.word("confirm.end_block", "Stop routing this block?"),
        ),
    ),
)

ADDRESS_DIFFERENCE: Final = resource(IpDifference, changes=False, actions=(REPAIR,))

RESOURCES: Final = (
    IP_RANGE,
    IP_ADDRESS,
    IPV6_ADDRESS,
    DELEGATED_RANGE,
    ROUTED_BLOCK,
    ADDRESS_DIFFERENCE,
)

#: On a range's page: what is in it.
RELATIONS: Final = tuple(
    RelationSpec(
        key=key,
        label=acts.word(f"relation.{key}", said),
        of="ip_range",
        list_code=resource_.data.code,
        filter="of_range",
        columns=columns,
    )
    for key, said, resource_, columns in (
        ("addresses", "Addresses", IP_ADDRESS, ("address", "allocation_type")),
        ("delegated", "Delegated ranges", DELEGATED_RANGE, ("prefix", "state")),
    )
)
