"""Sends that wait because their connector or connection can't serve them.

What was asked stays as it was: the same row, key, content and ability. Only a
code saying why is put on it, so that a person finds it. Nothing moves to
another connection by itself.

The failures a person can tell apart, by the delivery's ``error_code``:

* nothing to serve it: ``connector_missing``, ``connector_changed``,
  ``ability_missing``, ``ability_off``, ``connection_off``, ``no_connection``;
* ``timed_out``, ``connector_raised``: it may have arrived;
* ``malformed_answer``: an answer came that can't be read; it may have arrived;
* any code of a refused send: the other side's, or the connector's, "no".
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa

from dotmac_integration.capability_registry import CapabilityPayloadRejected
from dotmac_integration.dispatch import PreparedDispatch, settle
from dotmac_integration.planes import bindings, deliveries, installations
from dotmac_integration.policy import ExecutionPolicy
from dotmac_integration.retry import Outcome, OutcomeStatus

#: Why a send can't be prepared, as kept on the delivery.
HELD_CODES: Final = (
    "no_connection",
    "connection_off",
    "ability_off",
    "connector_missing",
    "connector_changed",
    "ability_missing",
    "configuration",
)
_WAITING: Final = ("pending", "retryable")


def hold(
    db: Any, tenant_id: UUID, delivery_id: UUID, code: str, *, wait: timedelta
) -> UUID | None:
    """Keep the reason on a waiting send and put off its next try. Returns the
    binding the first time this reason is kept; else ``None``."""
    held = deliveries(tenant_id)
    row = db.execute(
        sa.select(held.error_code, held.capability_binding_id)
        .where(
            held.tenant_id == tenant_id,
            held.id == delivery_id,
            held.state.in_(_WAITING),
        )
        .with_for_update()
    ).first()
    if row is None:
        return None
    db.execute(
        sa.update(held)
        .where(held.tenant_id == tenant_id, held.id == delivery_id)
        .values(error_code=code, next_attempt_at=datetime.now(UTC) + wait)
    )
    return None if row.error_code == code else row.capability_binding_id


def settle_answer(
    db: Any,
    delivery: Any,
    outcome: Outcome,
    *,
    prepared: PreparedDispatch,
    policy: ExecutionPolicy,
) -> Any:
    """``settle``; an answer that breaks the ability's contract is recorded as
    unreadable, for a person, and never tried again by itself."""
    try:
        return settle(db, delivery, outcome, prepared=prepared, policy=policy)
    except CapabilityPayloadRejected:  # raised before anything is written
        unreadable = Outcome(
            status=OutcomeStatus.RECONCILIATION_REQUIRED,
            error_code="malformed_answer",
            provider_reference=outcome.provider_reference,
            provider_status_code=outcome.provider_status_code,
        )
        return settle(db, delivery, unreadable, prepared=prepared, policy=policy)


#: ``error_code`` of a send a person closed unsent. It is never sent again.
NOT_SENT: Final = "not_sent"


class NotHeld(RuntimeError):
    """The send is not waiting any more, or never was held."""


def dont_send(
    db: Any,
    installation: Any,
    delivery_id: UUID,
    *,
    reason: str,
    actor_party_id: UUID | None,
) -> None:
    """Close one held send as not sent: the same row, key and content. A message
    is told to its owner as not sent; other owners read the closed state.

    ``LookupError``: not a send of this connection.
    """
    from dotmac_integration.operations import record_operation

    tenant_id = installation.tenant_id
    held, bound = deliveries(tenant_id), bindings(tenant_id)
    row = db.execute(
        sa.select(held, bound.state.label("switched"))
        .join(bound, bound.id == held.capability_binding_id)
        .where(
            held.tenant_id == tenant_id,
            held.id == delivery_id,
            bound.installation_id == installation.id,
        )
        .with_for_update(of=held)
        .execution_options(populate_existing=True)
    ).first()
    if row is None:
        raise LookupError(delivery_id)
    delivery = row[0]
    off = installation.state != "enabled" or row.switched != "enabled"
    if delivery.state not in _WAITING or not (off or delivery.error_code in HELD_CODES):
        raise NotHeld(delivery_id)
    was = delivery.error_code
    delivery.state = "dead_letter"
    delivery.error_code = NOT_SENT
    delivery.terminal_at = datetime.now(UTC)
    delivery.next_attempt_at = None
    delivery.leased_until = None
    record_operation(
        db,
        action="delivery.not_sent",
        entity_type="delivery_attempt",
        entity_id=str(delivery.id),
        actor_admin_id=actor_party_id,
        tenant_id=tenant_id,
        details={"reason": reason, "waited_for": was or "switched_off"},
    )
    _tell_message_owner(db, delivery)
    db.flush()


def waiting(
    db: Any, installation: Any
) -> tuple[list[tuple[str, int]], datetime | None]:
    """What waits for this connection, a number per ability, and since when the
    oldest: its held sends, messages written for it that the relay still holds,
    and record tellings not handed over."""
    held, bound = deliveries(installation.tenant_id), bindings(installation.tenant_id)
    rows = db.execute(
        sa.select(bound.capability_id, held.created_at)
        .join(bound, bound.id == held.capability_binding_id)
        .where(*_waiting_of(installation))
    ).all()
    found = [(_ability(capability), since) for capability, since in rows]
    found += [
        (f"{channel} message", since)
        for _, channel, since in _held_messages(db, installation)
    ]
    found += [
        ("record telling", send.occurred_at) for send in _tellings(db, installation)
    ]
    counts: dict[str, int] = {}
    for name, _ in found:
        counts[name] = counts.get(name, 0) + 1
    return sorted(counts.items()), min((since for _, since in found), default=None)


def dont_send_all(
    db: Any, installation: Any, *, reason: str, actor_party_id: UUID
) -> int:
    """Close everything that waits for a connection that is not on."""
    from dotmac_integration.operations import record_operation

    tenant_id = installation.tenant_id
    messages = _held_messages(db, installation)  # before the sends are closed
    held = deliveries(tenant_id)
    found = db.scalars(sa.select(held.id).where(*_waiting_of(installation))).all()
    for delivery_id in found:
        dont_send(
            db,
            installation,
            delivery_id,
            reason=reason,
            actor_party_id=actor_party_id,
        )
    for dispatch_id, _, _ in messages:
        record_operation(
            db,
            action="delivery.not_sent",
            entity_type="communication_dispatch",
            entity_id=str(dispatch_id),
            actor_admin_id=actor_party_id,
            tenant_id=tenant_id,
            details={"reason": reason, "waited_for": "switched_off"},
        )
        _close_message(db, tenant_id, dispatch_id)
    tellings = _tellings(db, installation)
    for send in tellings:
        send.status = "dropped"
    if tellings:
        record_operation(
            db,
            action="delivery.not_sent",
            entity_type="connector_installation",
            entity_id=str(installation.id),
            actor_admin_id=actor_party_id,
            tenant_id=tenant_id,
            details={"reason": reason, "record_tellings": len(tellings)},
        )
    db.flush()
    return len(found) + len(messages) + len(tellings)


def _ability(capability_id: str) -> str:
    """``payments.page.create.v1`` as ``payments page create``."""
    return capability_id.rsplit(".v", 1)[0].replace(".", " ").replace("_", " ")


def _tellings(db: Any, installation: Any) -> list[Any]:
    from dotmac_integration.models import TenantRecordSend, TenantRecordSubscription

    return list(
        db.scalars(
            sa.select(TenantRecordSend)
            .join(
                TenantRecordSubscription,
                TenantRecordSubscription.id == TenantRecordSend.subscription_id,
            )
            .where(
                TenantRecordSend.tenant_id == installation.tenant_id,
                TenantRecordSend.status == "waiting",
                TenantRecordSubscription.connection_id == installation.id,
            )
        )
    )


def _held_messages(db: Any, installation: Any) -> list[tuple[UUID, str, datetime]]:
    """``(dispatch, channel, written)`` of messages this connection would send
    that have no send yet: the relay holds them while it is off."""
    from dotmac_kernel.delivery_dispatch import DispatchError, load_dispatch
    from dotmac_kernel.delivery_models import DISPATCH_PENDING, CommunicationDispatch

    from dotmac_integration import messages
    from dotmac_integration.connector_source import connector_registry

    tenant_id = installation.tenant_id
    plugin = connector_registry().plugin(installation.connector_key)
    served = set(messages.channels_of(plugin))
    if not served:
        return []
    chosen = messages.senders(db, tenant_id)
    mine = str(installation.id)
    held = deliveries(tenant_id)
    with_a_send = {
        str(payload.get("dispatch_id"))
        for payload in db.scalars(
            sa.select(held.payload_json).where(
                *_waiting_of(installation), held.event_type == messages.MESSAGE_EVENT
            )
        )
    }
    out = []
    for row in db.execute(
        sa.select(
            CommunicationDispatch.dispatch_id,
            CommunicationDispatch.channel,
            CommunicationDispatch.category,
            CommunicationDispatch.created_at,
        ).where(
            CommunicationDispatch.tenant_id == tenant_id,
            CommunicationDispatch.status == DISPATCH_PENDING,
            CommunicationDispatch.channel.in_(served),
        )
    ).all():
        if str(row.dispatch_id) in with_a_send:
            continue
        try:
            named = load_dispatch(db, tenant_id, row.dispatch_id).message.connection
        except DispatchError:
            continue
        sender = (
            str(named)
            if named
            else chosen.get(f"{row.channel}:{row.category}")
            or chosen.get(f"{row.channel}:{messages.ANY_KIND}")
        )
        if sender == mine:
            out.append((row.dispatch_id, row.channel, row.created_at))
    return out


def _waiting_of(installation: Any) -> tuple[Any, ...]:
    tenant_id = installation.tenant_id
    held, bound = deliveries(tenant_id), bindings(tenant_id)
    own = sa.select(bound.id).where(
        bound.tenant_id == tenant_id, bound.installation_id == installation.id
    )
    return (
        held.tenant_id == tenant_id,
        held.state.in_(_WAITING),
        held.capability_binding_id.in_(own),
    )


def _tell_message_owner(db: Any, delivery: Any) -> None:
    from dotmac_integration.messages import MESSAGE_EVENT

    if delivery.event_type == MESSAGE_EVENT:
        dispatch_id = UUID(str(delivery.payload_json["dispatch_id"]))
        _close_message(db, delivery.tenant_id, dispatch_id)


def _close_message(db: Any, tenant_id: UUID, dispatch_id: UUID) -> None:
    from dotmac_kernel.delivery import record_receipt
    from dotmac_kernel.delivery_dispatch import (
        DispatchError,
        load_dispatch,
        settle_dispatch,
    )
    from dotmac_kernel.delivery_models import DELIVERY_REJECTED, DISPATCH_FAILED

    try:
        message = load_dispatch(db, tenant_id, dispatch_id).message
    except DispatchError:
        pass  # nothing left to say it about; the dispatch is still closed
    else:
        record_receipt(
            db,
            tenant_id,
            channel=message.channel,
            address=message.address,
            provider=message.channel,
            status=DELIVERY_REJECTED,
            dispatch_id=dispatch_id,
            request_fingerprint=message.request_fingerprint,
            response_code=NOT_SENT,
        )
    settle_dispatch(db, tenant_id, dispatch_id, DISPATCH_FAILED)


def retired_with_work(db: Any, tenant_id: UUID) -> list[Any]:
    """Retired connections that still have something unfinished."""
    held, bound = deliveries(tenant_id), bindings(tenant_id)
    connected = installations(tenant_id)
    unfinished = (
        sa.select(bound.installation_id)
        .join(held, held.capability_binding_id == bound.id)
        .where(
            held.tenant_id == tenant_id,
            held.state.in_((*_WAITING, "in_flight", "reconciliation_required")),
        )
    )
    return list(
        db.scalars(
            sa.select(connected)
            .where(
                connected.tenant_id == tenant_id,
                connected.state == "retired",
                connected.id.in_(unfinished),
            )
            .order_by(connected.name)
        )
    )


__all__ = [
    "HELD_CODES",
    "NOT_SENT",
    "NotHeld",
    "dont_send",
    "dont_send_all",
    "hold",
    "retired_with_work",
    "settle_answer",
    "waiting",
]
