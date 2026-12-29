"""Messages of one connection that did not get through, and sending them again.

One to send that waits for its next try is not here: it repeats by itself. One that
came in and was not taken is, with what its flow calls it and, where its owner said
one, the reason. What waits and can't be sent, because its connection, ability or
connector is off or gone, is here as ``held``. No other content of a message is read,
shown or recorded.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.delivery_requeue import (
    DispatchNotFound,
    RequeueRefused,
    requeue_dead_dispatch,
)

from dotmac_integration.connections import ConnectionRefused
from dotmac_integration.connector_source import connector_registry
from dotmac_integration.flows import declared_flows
from dotmac_integration.ingress import RECEIVED_WHILE_PAUSED
from dotmac_integration.local import apply_waiting
from dotmac_integration.operations import (
    NotRepairable,
    replay_delivery,
    replay_receipt,
)
from dotmac_integration.outcome_told import OWNERS_TO_REPEAT, owner_repeats
from dotmac_integration.outstanding import HELD_CODES, NOT_SENT
from dotmac_integration.planes import bindings, deliveries, receipts
from dotmac_integration.refused import REFUSED, called
from dotmac_integration.retention import is_redacted

#: The most of each kind one page lists.
LIMIT: Final = 50
_SENT_STATES: Final = ("dead_letter", "reconciliation_required")
_RECEIVED_STATES: Final = ("dead_letter",)
_AGAIN_STATES: Final = ("retryable",)
_GONE: Final = "This message can no longer be sent again"


@dataclass(frozen=True, slots=True)
class Failed:
    kind: str  # "sent" | "received" | "held"
    id: UUID
    capability_id: str
    code: str
    when: datetime
    #: It may have arrived: sending it again needs that said first.
    unknown: bool
    #: A record that came in: what its flow calls it, or else the list's own label.
    name: str = ""
    #: Its owner's sentence, where it said one.
    why: str = ""
    #: It is tried again by itself.
    again: bool = False


def listed(db: Any, installation: Any) -> list[Failed]:
    """Newest first."""
    tenant_id = installation.tenant_id
    bound = bindings(tenant_id)
    table = deliveries(tenant_id)
    rows = db.execute(
        sa.select(
            table.id,
            bound.capability_id,
            table.state,
            table.error_code,
            table.created_at,
        )
        .join(bound, bound.id == table.capability_binding_id)
        .where(
            table.tenant_id == tenant_id,
            bound.installation_id == installation.id,
            table.state.in_(_SENT_STATES),
            # closed by a person as not sent
            sa.func.coalesce(table.error_code, "") != NOT_SENT,
        )
        .order_by(table.created_at.desc(), table.id)
        .limit(LIMIT)
    ).all()
    found = [
        Failed(
            kind="sent",
            id=row_id,
            capability_id=capability_id,
            code=code or "",
            when=at,
            unknown=state == "reconciliation_required",
        )
        for row_id, capability_id, state, code, at in rows
    ]
    found += _received(db, installation, _RECEIVED_STATES)
    found += _received(db, installation, _AGAIN_STATES)
    found += _held(db, installation)
    return sorted(found, key=lambda item: item.when, reverse=True)


def _received(db: Any, installation: Any, states: tuple[str, ...]) -> list[Failed]:
    tenant_id = installation.tenant_id
    bound, table = bindings(tenant_id), receipts(tenant_id)
    # the platform's own receipts are of no list
    list_name = getattr(table, "job_key", sa.null())
    rows = db.execute(
        sa.select(
            table.id,
            bound.capability_id,
            table.state,
            table.error_code,
            table.error_detail,
            list_name.label("list_name"),
            table.payload_json,
            table.received_at,
        )
        .join(bound, bound.id == table.capability_binding_id)
        .where(
            table.tenant_id == tenant_id,
            bound.installation_id == installation.id,
            table.state.in_(states),
        )
        .order_by(table.received_at.desc(), table.id)
        .limit(LIMIT)
    ).all()
    flows = {(flow.capability_id, flow.resource): flow for flow in declared_flows()}
    found = []
    for row in rows:
        flow = flows.get((row.capability_id, row.list_name))
        name = called(flow, row.payload_json)
        found.append(
            Failed(
                kind="received",
                id=row.id,
                capability_id=row.capability_id,
                code=row.error_code or "",
                when=row.received_at,
                unknown=False,
                name=name or (flow.label.default if flow else ""),
                why=str(row.error_detail or "") if row.error_code == REFUSED else "",
                again=row.state in _AGAIN_STATES,
            )
        )
    return found


def _held(db: Any, installation: Any) -> list[Failed]:
    tenant_id = installation.tenant_id
    bound, table = bindings(tenant_id), deliveries(tenant_id)
    off = installation.state != "enabled"
    stuck = (
        sa.true()
        if off
        else sa.or_(bound.state != "enabled", table.error_code.in_(HELD_CODES))
    )
    rows = db.execute(
        sa.select(
            table.id,
            bound.capability_id,
            bound.state,
            table.error_code,
            table.created_at,
        )
        .join(bound, bound.id == table.capability_binding_id)
        .where(
            table.tenant_id == tenant_id,
            bound.installation_id == installation.id,
            table.state.in_(("pending", "retryable")),
            stuck,
        )
        .order_by(table.created_at.desc(), table.id)
        .limit(LIMIT)
    ).all()
    found = []
    for row_id, capability_id, switched, code, at in rows:
        if off:
            code = "connection_off"
        elif switched != "enabled":
            code = "ability_off"
        found.append(
            Failed(
                kind="held",
                id=row_id,
                capability_id=capability_id,
                code=code or "",
                when=at,
                unknown=False,
            )
        )
    return found


def _requeue(
    db: Any,
    tenant_id: UUID,
    row: Any,
    actor_party_id: UUID,
    reason: str,
    may_arrive_twice: bool,
) -> None:
    """A message goes back by the message itself, so that it can't leave twice:
    one already waiting, perhaps on another connection, is refused."""
    try:
        done = requeue_dead_dispatch(
            db,
            tenant_id,
            dispatch_id=UUID(str(row.payload_json["dispatch_id"])),
            actor_id=str(actor_party_id),
            reason=reason,
            acknowledge_possible_duplicate=may_arrive_twice,
        )
    except (DispatchNotFound, RequeueRefused):
        raise ConnectionRefused({"": _GONE}) from None
    if not done.requeued:
        raise ConnectionRefused({"": "It is already waiting to be sent"})


def _apply_held(db: Any, installation: Any, row: Any) -> None:
    """A notice taken in while the connection was paused, on a person's press.
    A delivery report waits for the worker, which reads it on any connection."""
    plugin = connector_registry().plugin(installation.connector_key)
    if row.event_type in getattr(plugin, "report_event_types", ()):
        return
    db.flush()
    applied, _ = apply_waiting(
        db, tenant_id=installation.tenant_id, receipt_ids=[row.id], paused=True
    )
    if not applied:
        raise ConnectionRefused(
            {"": "It could not be applied. It stays here to be tried again."}
        )


def send_again(
    db: Any,
    installation: Any,
    *,
    kind: str,
    row_id: UUID,
    actor_party_id: UUID,
    may_arrive_twice: bool = False,
) -> None:
    """Put one failed message of this connection back in line.

    ``LookupError``: not a message of this connection.
    """
    tenant_id = installation.tenant_id
    if kind not in ("sent", "received"):
        raise LookupError(kind)
    table = deliveries(tenant_id) if kind == "sent" else receipts(tenant_id)
    bound = bindings(tenant_id)
    row = db.execute(
        sa.select(table)
        .join(bound, bound.id == table.capability_binding_id)
        .where(
            table.tenant_id == tenant_id,
            table.id == row_id,
            bound.installation_id == installation.id,
        )
        .with_for_update(of=table)
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if row is None:
        raise LookupError(row_id)
    reason = "sent again from the connection page"
    try:
        if kind == "received":
            if is_redacted(row):
                raise ConnectionRefused({"": _GONE})
            # its own save: a notice that can't be applied keeps waiting
            with db.begin_nested():
                held = row.error_code == RECEIVED_WHILE_PAUSED
                replay_receipt(db, row, actor_admin_id=actor_party_id, reason=reason)
                row.next_attempt_at = None
                if held and installation.state != "enabled":
                    _apply_held(db, installation, row)
        else:
            from dotmac_integration.messages import MESSAGE_EVENT

            if row.state == "reconciliation_required" and not may_arrive_twice:
                raise ConnectionRefused(
                    {"": "Tick the box: this message may already have arrived"}
                )
            # A retryable one repeats by itself; it is not brought forward here.
            if row.state not in _SENT_STATES or row.error_code == NOT_SENT:
                raise ConnectionRefused({"": _GONE})
            if owner_repeats(row.event_type):
                raise ConnectionRefused({"": OWNERS_TO_REPEAT})
            if row.event_type == MESSAGE_EVENT:
                # the message waits again and is handed over afresh, by whichever
                # sender is on now; this delivery leaves only through that
                _requeue(db, tenant_id, row, actor_party_id, reason, may_arrive_twice)
                db.flush()
                return
            replay_delivery(
                db,
                row,
                actor_admin_id=actor_party_id,
                reason=reason,
                acknowledge_possible_duplicate=may_arrive_twice,
            )
    except NotRepairable:
        raise ConnectionRefused({"": _GONE}) from None
    db.flush()


__all__ = ["LIMIT", "Failed", "listed", "send_again"]
