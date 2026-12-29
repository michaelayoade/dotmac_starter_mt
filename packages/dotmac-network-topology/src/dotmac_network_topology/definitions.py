"""Links between devices and sites, said beside their table: declared by a
person or seen on the network, and withdrawn by an action."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import UUID

from dotmac_kernel import record_kind
from dotmac_kernel.audit_columns import audited
from dotmac_kernel.dataset_query import computed
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    choice,
    day,
    existing,
    flag,
    kind,
    moment,
    none,
    reference,
    removed_only,
    text,
    whole,
)
from dotmac_kernel.doctype_resource import resource
from dotmac_kernel.lists import ActionField, ActionRefused, ListContext
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import select

from dotmac_network_topology import reported, service
from dotmac_network_topology.contracts import (
    DeclareLink,
    Direction,
    LinkKind,
    LinkState,
    ResolveForwarding,
    WithdrawLink,
)
from dotmac_network_topology.models import Link, PathProjection, ReportedLink
from dotmac_network_topology.retire import RETIRE_PATH

READ = "network_topology.network_link.read"
CHANGE = "network_topology.network_link.change"
_SHOWN = Use.LIST | Use.PAGE
_PICKED = _SHOWN | Use.FILTER
_NAMED = _SHOWN | Use.SEARCH | Use.CREATE
_PORT = Use.CREATE
_PORT_WHY = "a port of the device inventory, which this module does not need"

# The module keeps its own event table; no second history.
audited(record=False)(Link)
existing(
    Link,
    kind(
        "network_link",
        "Network link",
        read=READ,
        change=CHANGE,
        lifecycle=none("declared, seen or withdrawn"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="left_ref",
        ends="withdrawn_at",
    ),
    forms=True,
    left_ref=text("From", 200, uses=_NAMED),
    right_ref=text("To", 200, uses=_NAMED),
    left_port_id=reference(
        "Port at From",
        why=_PORT_WHY,
        of="network_inventory.device_port",
        kept="left_port_name",
        uses=_PORT,
    ),
    left_port_name=text("Port at From", 120, uses=_SHOWN),
    right_port_id=reference(
        "Port at To",
        why=_PORT_WHY,
        of="network_inventory.device_port",
        kept="right_port_name",
        uses=_PORT,
    ),
    right_port_name=text("Port at To", 120, uses=_SHOWN),
    kind=choice("Kind", LinkKind, uses=_PICKED | Use.CREATE),
    direction=choice("Direction", Direction, uses=_PICKED | Use.CREATE),
    state=choice("Status", LinkState, uses=_PICKED),
    cost=whole("Cost", uses=_SHOWN),
    suggested_feeder=text("Devices say it is fed by", 200, uses=_SHOWN),
    observed_at=moment("Last seen", uses=_SHOWN),
)


def _word(code: str, said: str) -> LocalizedText:
    return LocalizedText(f"network_topology.{code}", said)


_NOT_NOW = _word("refused.not_now", "This link is already withdrawn.")


def _declare(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    made = service.declare_link(
        ctx.db,
        tenant_id=ctx.tenant_id,
        command=DeclareLink(
            left_ref=values["left_ref"],
            right_ref=values["right_ref"],
            kind=LinkKind(values["kind"]),
            source_ref=f"declared:{record_id}",
            direction=values.get("direction") or Direction.BIDIRECTIONAL.value,
        ),
    ).id
    link = ctx.db.get(Link, made)
    for column in (
        "left_port_id",
        "left_port_name",
        "right_port_id",
        "right_port_name",
    ):
        setattr(link, column, values.get(column))
    ctx.db.flush()
    return made


def _withdraw(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    held = ctx.db.get(Link, record_id)
    if held is None or held.state == LinkState.WITHDRAWN.value:
        raise ActionRefused(_NOT_NOW)
    service.withdraw_link(
        ctx.db,
        tenant_id=ctx.tenant_id,
        command=WithdrawLink(
            link_id=record_id,
            expected=LinkState(held.state),
            reason=values["why"],
            source_ref=ctx.actor_id,
        ),
    )


_NOT_REPORTED = _word("refused.not_reported", "The devices report nothing to confirm.")
_NOT_SAID = _word("refused.direction", "That can't be said of this link.")


def _say(ctx: ListContext, record_id: UUID, feeder: str | None) -> None:
    try:
        service.set_feeds(
            ctx.db,
            tenant_id=ctx.tenant_id,
            link_id=record_id,
            feeder=feeder,
            by=str(ctx.actor_id),
        )
    except service.TopologyError:
        raise ActionRefused(_NOT_SAID) from None


def _feeds(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    held = ctx.db.get(Link, record_id)
    if held is None:
        raise ActionRefused(_NOT_SAID)
    ends = {"from": held.left_ref, "to": held.right_ref, "neither": None}
    _say(ctx, record_id, ends[values["which"]])


def _confirm(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    held = ctx.db.get(Link, record_id)
    if held is None or held.suggested_feeder is None:
        raise ActionRefused(_NOT_REPORTED)
    _say(ctx, record_id, held.suggested_feeder)


def _reported(db: Any, scope: Any, ids: Any, viewer: object) -> Any:
    return reported.reported_of(db, scope.tenant_id, ids)


def _against(db: Any, scope: Any, ids: Any, viewer: object) -> Any:
    return reported.against_records(db, scope.tenant_id, ids)


audited(record=False)(ReportedLink)
existing(
    ReportedLink,
    kind(
        "reported_link",
        "Reported link",
        # a right of its own: a kind's list takes its name from the read right
        read="network_topology.reported_link.read",
        change="network_topology.reported_link.change",
        ends=removed_only("the device no longer reports it"),
        lifecycle=none("as the device last reported it"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="reporter_ref",
        plural="Links the devices report",
    ),
    forms=True,
    reporter_ref=text("Device", 200, uses=_SHOWN | Use.SEARCH),
    reporter_port=text("Its port", 120, uses=_SHOWN),
    other_ref=text("Sees", 200, uses=_SHOWN | Use.SEARCH),
    other_port=text("Port there", 120, uses=_SHOWN),
    seen_at=moment("Seen", uses=_SHOWN | Use.SORT),
)
REPORTED = resource(
    ReportedLink,
    changes=False,
    computed=(computed("against_records", "In the records", _against),),
)


LINK = resource(
    Link,
    computed=(computed("reported", "Reported by devices", _reported),),
    create=_declare,
    changes=False,
    actions=(
        record_kind.action(
            "feeds",
            _word("action.feeds", "Feeds"),
            CHANGE,
            _feeds,
            ask=(
                ActionField(
                    "which",
                    _word("ask.which", "Which way"),
                    "select",
                    required=True,
                    options=(
                        ("from", _word("way.from", "From feeds To")),
                        ("to", _word("way.to", "To feeds From")),
                        ("neither", _word("way.neither", "Two-way")),
                    ),
                ),
            ),
            refusals=(_NOT_SAID,),
        ),
        record_kind.action(
            "confirm_reported",
            _word("action.confirm_reported", "Confirm what the devices say"),
            CHANGE,
            _confirm,
            confirm=_word("confirm.confirm_reported", "Set the direction from them?"),
            refusals=(_NOT_REPORTED, _NOT_SAID),
        ),
        record_kind.action(
            "withdraw",
            _word("action.withdraw", "Withdraw"),
            CHANGE,
            _withdraw,
            ask=(
                ActionField(
                    "why", _word("ask.why", "Reason"), required=True, max_length=200
                ),
            ),
            refusals=(_NOT_NOW,),
        ),
    ),
)
audited(record=False)(PathProjection)
# No recycle bin: retiring by a day is its removal. A retired one stays readable
# and is not offered for a new choice (``ends=True`` on the day).
existing(
    PathProjection,
    kind(
        "network_path",
        "Network path",
        read="network_topology.network_path.read",
        change="network_topology.network_path.change",
        ends="retired_on",
        lifecycle=none("worked out from the links"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="source_ref",
        plural="Network paths",
    ),
    forms=True,
    source_ref=text("From", 200, uses=_NAMED),
    destination_ref=text("To", 200, uses=_NAMED),
    reachable=flag("A way is known", False, uses=_PICKED),
    total_cost=whole("Cost", uses=_SHOWN),
    as_of=moment("Worked out", uses=_SHOWN | Use.SORT),
    retired_on=day("Retired on", uses=_PICKED, ends=True),
)


def _work_out(
    db: Any, tenant_id: UUID, source: str, destination: str, now: Any
) -> UUID:
    links = db.scalars(
        select(Link.id).where(
            Link.tenant_id == tenant_id, Link.state != LinkState.WITHDRAWN.value
        )
    ).all()
    return service.resolve_forwarding(
        db,
        tenant_id=tenant_id,
        command=ResolveForwarding(source, destination, tuple(links), (), now),
    ).id


def _ask_path(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    found = _work_out(
        ctx.db,
        ctx.tenant_id,
        values["source_ref"],
        values["destination_ref"],
        ctx.now,
    )
    row = ctx.db.get(PathProjection, found)
    row.retired_on = None
    return found


def _again(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    row = ctx.db.get(PathProjection, record_id)
    if row is not None and row.tenant_id == ctx.tenant_id:
        _work_out(ctx.db, ctx.tenant_id, row.source_ref, row.destination_ref, ctx.now)
        row.retired_on = None  # worked out again: in use again


def _through(db: Any, scope: Any, ids: Any, viewer: object) -> dict[UUID, str]:
    rows = db.execute(
        select(PathProjection.id, PathProjection.hop_refs).where(
            PathProjection.tenant_id == scope.tenant_id,
            PathProjection.id.in_(list(ids)),
        )
    )
    return {row_id: " > ".join(hops) for row_id, hops in rows}


PATH = resource(
    PathProjection,
    create=_ask_path,
    changes=False,
    computed=(computed("through", "Through", _through),),
    actions=(
        record_kind.action(
            "again",
            _word("action.again", "Work it out again"),
            "network_topology.network_path.change",
            _again,
            confirm=_word("confirm.again", "Work it out from the links again?"),
        ),
        RETIRE_PATH,
    ),
)

RESOURCES = (LINK, PATH, REPORTED)

__all__ = ["RESOURCES"]
