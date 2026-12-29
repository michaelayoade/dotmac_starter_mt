"""Sites, devices and ports.

Said beside the tables that exist (``doctype.existing``): lists and record
pages come from here. A form, the API or an import writes them only through this
module's commands.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final
from uuid import UUID

from dotmac_kernel import record_kind
from dotmac_kernel.audit_columns import audited
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    day,
    existing,
    kind,
    link,
    moment,
    none,
    position,
    text,
    whole,
)
from dotmac_kernel.doctype_resource import resource
from dotmac_kernel.lists import ActionField, ActionRefused, ListContext
from dotmac_kernel.viewer_rights import rights_where_installed
from dotmac_kernel.web_surfaces import LocalizedText

from dotmac_network_inventory import service
from dotmac_network_inventory.contracts import (
    AdmitNode,
    ArchiveNode,
    DefineVlan,
    NodeKind,
    NodeState,
    RegisterPort,
    RegisterSite,
)
from dotmac_network_inventory.device_links import DEVICE_LINKS
from dotmac_network_inventory.ends import RETIRE_PORT, RETIRE_SITE, RETIRE_VLAN
from dotmac_network_inventory.models import Node, Port, Site, Vlan

_SHOWN: Final = Use.LIST | Use.PAGE
_NAMED: Final = _SHOWN | Use.SEARCH
_PICKED: Final = _SHOWN | Use.FILTER
_PAGE: Final = Use.PAGE
#: Asked when the record is made; ``_EDIT`` also when it is changed.
_MADE: Final = Use.CREATE
_EDIT: Final = Use.CREATE | Use.CHANGE

# These modules keep their own event tables; no second history.
audited(record=False)(Site)
audited(record=False)(Node)
audited(record=False)(Port)
audited(record=False)(Vlan)
existing(
    Site,
    kind(
        "network_site",
        "Network site",
        read="network_inventory.network_site.read",
        change="network_inventory.network_site.change",
        lifecycle=none("made and archived by commands"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
        plural="Network sites",
        ends="retired_on",
    ),
    forms=True,
    name=text("Name", 160, uses=_NAMED | _EDIT),
    code=text("Code", 80, uses=_NAMED | _MADE),
    site_kind=text("Kind", 80, uses=_PICKED | _EDIT),
    location_ref=text("Location", 200, uses=_PAGE | _EDIT),
    position=position("Map point", uses=_PAGE | _EDIT),
    retired_on=day("Retired on", uses=_PICKED, ends=True),
)

existing(
    Node,
    kind(
        "network_device",
        "Network device",
        read="network_inventory.network_device.read",
        change="network_inventory.network_device.change",
        lifecycle=none("states are moved by commands"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
        plural="Network devices",
        ends="archived_at",
        same_record=("code",),
    ),
    forms=True,
    name=text("Name", 160, uses=_NAMED | _EDIT),
    code=text("Code", 80, uses=_NAMED | _MADE),
    kind=text("Kind", 40, uses=_PICKED | _MADE),
    state=text("Status", 24, uses=_PICKED),
    site_id=link("network_site", "Site", uses=_PICKED | _EDIT),
    management_identity=text("Management identity", 200, uses=_PAGE | _MADE),
    admitted_at=moment("Admitted", uses=_PAGE),
)

existing(
    Port,
    kind(
        "device_port",
        "Port",
        read="network_inventory.device_port.read",
        change="network_inventory.device_port.change",
        lifecycle=none("registered with its device"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
        plural="Ports",
        ends="retired_on",
    ),
    forms=True,
    name=text("Name", 120, uses=_NAMED | _EDIT),
    port_kind=text("Kind", 80, uses=_PICKED | _EDIT),
    node_id=link("network_device", "Device", uses=_PICKED | _MADE),
    retired_on=day("Retired on", uses=_PICKED, ends=True),
)

existing(
    Vlan,
    kind(
        "vlan",
        "VLAN",
        read="network_inventory.vlan.read",
        change="network_inventory.vlan.change",
        lifecycle=none("defined once"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
        plural="VLANs",
        ends="retired_on",
        same_record=("vlan_id", "site_ref"),
    ),
    forms=True,
    name=text("Name", 160, uses=_NAMED | _EDIT),
    vlan_id=whole("Number", uses=_SHOWN | _MADE),
    purpose=text("Purpose", 120, uses=_PICKED | _EDIT),
    site_ref=text("Site reference", 200, uses=_PAGE | _MADE),
    retired_on=day("Retired on", uses=_PICKED, ends=True),
)


def _make_site(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    command = RegisterSite(
        values["code"],
        values["name"],
        values["site_kind"],
        values.get("location_ref"),
    )
    made = service.register_site(ctx.db, tenant_id=ctx.tenant_id, command=command)
    if point := values.get("position"):
        _change_site(ctx, made.id, {"position": point})
    return made.id


def _change_site(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    service.revise_site(
        ctx.db, tenant_id=ctx.tenant_id, site_id=record_id, changes=values
    )


def _make_device(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    command = AdmitNode(
        site_id=values["site_id"],
        code=values["code"],
        name=values["name"],
        kind=NodeKind(values["kind"]),
        management_identity=values["management_identity"],
    )
    made = service.admit_node(ctx.db, tenant_id=ctx.tenant_id, command=command)
    if not made.created:
        raise service.NetworkInventoryConflict("that device is already admitted")
    return made.node.id


def _change_device(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    service.revise_node(
        ctx.db, tenant_id=ctx.tenant_id, node_id=record_id, changes=values
    )


def _make_port(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    command = RegisterPort(values["node_id"], values["name"], values["port_kind"])
    return service.register_port(ctx.db, tenant_id=ctx.tenant_id, command=command).id


def _change_port(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    service.revise_port(
        ctx.db, tenant_id=ctx.tenant_id, port_id=record_id, changes=values
    )


def _make_vlan(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    command = DefineVlan(
        values["vlan_id"], values["name"], values["purpose"], values.get("site_ref")
    )
    return service.define_vlan(ctx.db, tenant_id=ctx.tenant_id, command=command).id


def _change_vlan(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    service.revise_vlan(
        ctx.db, tenant_id=ctx.tenant_id, vlan_id=record_id, changes=values
    )


NETWORK_SITE: Final = resource(
    Site, create=_make_site, change=_change_site, actions=(RETIRE_SITE,)
)


def _word(code: str, said: str) -> LocalizedText:
    return LocalizedText(f"network_inventory.{code}", said)


_ARCHIVED: Final = _word("refused.archived", "This device is already archived.")


def _archive(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    held = ctx.db.get(Node, record_id)
    if held is None or held.state == NodeState.ARCHIVED.value:
        raise ActionRefused(_ARCHIVED)
    service.archive_node(
        ctx.db,
        tenant_id=ctx.tenant_id,
        command=ArchiveNode(
            node_id=record_id,
            expected=NodeState(held.state),
            reason=values["why"],
            actor_ref=str(ctx.actor_id),
        ),
    )


NETWORK_DEVICE: Final = resource(
    Node,
    asks_rights=rights_where_installed("ipam.ip_address.change"),
    create=_make_device,
    change=_change_device,
    actions=(
        *DEVICE_LINKS,
        record_kind.action(
            "archive",
            _word("action.archive", "Archive"),
            "network_inventory.network_device.change",
            _archive,
            ask=(
                ActionField(
                    "why", _word("ask.why", "Reason"), required=True, max_length=200
                ),
            ),
            refusals=(_ARCHIVED,),
        ),
    ),
)
DEVICE_PORT: Final = resource(
    Port, create=_make_port, change=_change_port, actions=(RETIRE_PORT,)
)
NETWORK_VLAN: Final = resource(
    Vlan, create=_make_vlan, change=_change_vlan, actions=(RETIRE_VLAN,)
)

RESOURCES: Final = (NETWORK_SITE, NETWORK_DEVICE, DEVICE_PORT, NETWORK_VLAN)
