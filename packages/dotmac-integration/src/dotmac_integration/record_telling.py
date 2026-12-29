"""Telling an outside address that a record was made, changed or moved.

A subscription is a connection of the ``webhook`` connector, one kind of record,
which event and which fields. The events are heard where the automations hear
them; what happens is only noted in the same save, and a job sends it. A value
is read when it is sent, and what may be sent is checked again then.

"On a schedule" notes, every so many hours, the records changed since the last
told change, looking back by a setting for saves that were still open.

A module says, per kind, what of it may go outside, by contributing to
``TOLD_POINT`` (a ``Partner`` whose target is ``{kind: {...}}``): the
``events``, the columns for ``number`` and ``status``, which always go, and for
``name``, ``address``, ``phone`` and ``mail`` a column or a reader
``(db, scope, ids, viewer) -> {id: text}``, each a tick of its own, off at the
start. What isn't declared isn't offered. Whatever is declared, never: hidden
values, private columns, bank details, attachments, or a kind holding staff's
pay. Nothing that happened before a subscription, or while it was stopped, is
sent.

What a load from a file makes or changes isn't told by itself: no telling is
noted for it, and a schedule passes over that change. The lists another
application reads are not touched by this.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, Final
from uuid import UUID, uuid4

import sqlalchemy as sa
from dotmac_kernel.audit_columns import declaration_of, looks_secret
from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.doctype import field_of, kind_named, never_outward
from dotmac_kernel.file_origin import from_a_file
from dotmac_kernel.record_secrets import Secret
from dotmac_kernel.settings_models import SettingDomain, SettingValueType
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve

from dotmac_integration import telling_address
from dotmac_integration.models import TenantRecordSend, TenantRecordSubscription
from dotmac_integration.planes import bindings, deliveries

CONNECTOR_KEY: Final = "webhook"
TELL: Final = "records.tell.v1"
EVENT: Final = "integration.record_told.v1"
_BATCH: Final = 200
#: the longest a schedule may be: a year
MOST_HOURS: Final = 8760
LOOK_BACK: Final = SettingSpec[int](
    domain=SettingDomain("integration"),
    key="records.schedule_look_back_minutes",
    value_type=SettingValueType("integer"),
    default=60,
    label="Scheduled telling: how long a save may take and still be told",
    min_value=1,
    max_value=1440,
)
_log = logging.getLogger(__name__)
UNTOLD: Final = "untold"
register_specs([LOOK_BACK])
#: Where a module says what of its records may go outside.
TOLD_POINT: Final = "integration.told_outside"
ALWAYS: Final = ("number", "status")
TICKS: Final = ("name", "address", "phone", "mail")
EVENTS: Final = ("made", "changed", "status")
_NEVER_NAMED: Final = re.compile(r"bank|iban|nuban|sort_code|attach")

STOP_AFTER: Final = SettingSpec[int](
    domain=SettingDomain("integration"),
    key="records.stop_after_failures",
    value_type=SettingValueType("integer"),
    default=20,
    label="Stop telling an address after this many failures in a row",
    min_value=1,
    max_value=1000,
)
register_specs([STOP_AFTER])


def _declarations() -> dict[str, Mapping[str, Any]]:
    try:
        entries = active_contributions(TOLD_POINT)
    except ContributionError:
        return {}
    out: dict[str, Mapping[str, Any]] = {}
    for entry in entries:
        out.update(entry.target)  # type: ignore[attr-defined]
    return out


def _column_may_go(table: Any, name: str) -> bool:
    column = table.columns.get(name)
    if column is None or _NEVER_NAMED.search(name) or looks_secret(name):
        return False
    said = field_of(column)
    held = declaration_of(table)
    return not (
        name == "tenant_id"
        or (said is not None and said.secret)
        or (held is not None and name in held.private)
        or isinstance(column.type, Secret)
    )


def told(kind_code: str) -> dict[str, Any]:
    """Word to column or reader of what may be sent of this kind; empty: nothing."""
    said = _declarations().get(kind_code)
    found = kind_named(kind_code)
    if said is None or found is None or never_outward(kind_code):
        return {}
    table = found[1]
    out: dict[str, Any] = {}
    for word in (*ALWAYS, *TICKS):
        source = said.get(word)
        if isinstance(source, str) and _column_may_go(table, source):
            out[word] = source
        elif word in TICKS and callable(source):
            out[word] = source
    return out


def told_events(kind_code: str) -> tuple[str, ...]:
    said = _declarations().get(kind_code) or {}
    return tuple(e for e in said.get("events", EVENTS) if e in EVENTS)


def sendable_kinds() -> list[Any]:
    found = (kind_named(code) for code in _declarations() if told(code))
    return sorted(
        (one[0] for one in found if one is not None), key=lambda kind: kind.plural
    )


def address_changed(db: Any, installation: Any, old: str, new: str) -> None:
    """The connection points somewhere else now. Its tellings stop until
    somebody who may tell outside confirms the new address, and what was not
    handed over is not sent there."""
    from dotmac_integration.outstanding import NotHeld, dont_send

    tenant_id = installation.tenant_id
    now = datetime.now(UTC)
    found = db.scalars(
        sa.select(TenantRecordSubscription)
        .where(
            TenantRecordSubscription.tenant_id == tenant_id,
            TenantRecordSubscription.connection_id == installation.id,
        )
        .with_for_update()
    ).all()
    if not found:
        return
    by_id = {}
    newly = 0
    for subscription in found:
        # the first change's moment is kept: it marks what the change stopped
        changed_at = subscription.address_changed_at or now
        if subscription.address_changed_at is None:
            subscription.not_told = 0
        newly += subscription.stopped_at is None
        subscription.stopped_at = subscription.stopped_at or changed_at
        subscription.address_changed_at = changed_at
        subscription.new_address = telling_address.shown(old, new)
        subscription.confirmed_at = subscription.confirmed_by_name = None
        by_id[subscription.id] = subscription
    waiting = db.scalars(
        sa.select(TenantRecordSend)
        .where(
            TenantRecordSend.tenant_id == tenant_id,
            TenantRecordSend.subscription_id.in_(list(by_id)),
            TenantRecordSend.status == "waiting",
        )
        .with_for_update()
    ).all()
    for send in waiting:
        send.status = "dropped"
        _count_left_out(by_id[send.subscription_id])
    held, bound = deliveries(tenant_id), bindings(tenant_id)
    # only what still waits is read and locked
    queued = db.execute(
        sa.select(held.id, TenantRecordSend.subscription_id)
        .join(bound, bound.id == held.capability_binding_id)
        .join(TenantRecordSend, TenantRecordSend.delivery_id == held.id)
        .where(
            held.tenant_id == tenant_id,
            held.event_type == EVENT,
            held.state.in_(("pending", "retryable")),
            bound.installation_id == installation.id,
        )
    ).all()
    for delivery_id, subscription_id in queued:
        try:
            dont_send(
                db,
                installation,
                delivery_id,
                reason="The connection's address was changed",
                actor_party_id=None,
            )
        except NotHeld:  # under way or ended: nothing to close
            continue
        if subscription_id in by_id:
            _count_left_out(by_id[subscription_id])
    if newly:
        telling_address.tell_stopped(db, tenant_id, installation, newly, now)
    db.flush()


def _count_left_out(subscription: Any) -> None:
    """Only for one the change of address stopped, not a person or failures."""
    if subscription.stopped_at == subscription.address_changed_at:
        subscription.not_told += 1


def untold_of(subscription: Any) -> Any:
    """What happened while the address waited, one row each."""
    return (
        TenantRecordSend.tenant_id == subscription.tenant_id,
        TenantRecordSend.subscription_id == subscription.id,
        TenantRecordSend.status == UNTOLD,
    )


def not_told_count(db: Any, subscription: Any) -> int:
    """What was not told while the address waited. A schedule notes nothing
    meanwhile, so its changed records are counted now."""
    count = subscription.not_told or 0
    if subscription.address_changed_at is None:
        return count
    count += db.scalar(
        sa.select(sa.func.count())
        .select_from(TenantRecordSend)
        .where(*untold_of(subscription))
    )
    if (
        subscription.on_event != "schedule"
        or subscription.stopped_at != subscription.address_changed_at
    ):
        return count
    found = kind_named(subscription.record_kind)
    if found is None or not can_be_scheduled(subscription.record_kind):
        return count
    table = found[1]
    return count + db.scalar(
        sa.select(sa.func.count())
        .select_from(table)
        .where(
            table.c.tenant_id == subscription.tenant_id,
            # from what it last told: that was not sent either
            table.c.updated_at
            > (subscription.last_change_at or subscription.address_changed_at),
        )
    )


def may_leave(db: Any, delivery: Any) -> bool:
    """A telling goes only to a confirmed address: its subscription exists,
    waits for no confirmation, and it was written after the last one."""
    row = db.execute(
        sa.select(
            TenantRecordSubscription.address_changed_at,
            TenantRecordSubscription.confirmed_at,
        )
        .join(
            TenantRecordSend,
            TenantRecordSend.subscription_id == TenantRecordSubscription.id,
        )
        .where(
            TenantRecordSend.tenant_id == delivery.tenant_id,
            TenantRecordSend.delivery_id == delivery.id,
        )
    ).first()
    if row is None:
        return False
    changed_at, confirmed_at = row
    return changed_at is None and (
        confirmed_at is None or delivery.created_at > confirmed_at
    )


def not_to_this_address(db: Any, delivery: Any) -> None:
    """Close a claimed telling as not sent; it cannot be sent again."""
    from dotmac_integration.operations import record_operation
    from dotmac_integration.outstanding import NOT_SENT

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
        actor_admin_id=None,
        tenant_id=delivery.tenant_id,
        details={"reason": "The address is not confirmed for this telling"},
    )
    db.flush()


def can_be_scheduled(kind_code: str) -> bool:
    """Told on a schedule: its changes are told of, and a row says when."""
    found = kind_named(kind_code)
    return (
        found is not None
        and "changed" in told_events(kind_code)
        and "updated_at" in found[1].columns
    )


def _collect_scheduled(db: Any, tenant_id: UUID, now: datetime) -> None:
    """Note what changed for each subscription whose hour has come, each on its
    own: one that fails stops no other."""
    subscriptions = db.scalars(
        sa.select(TenantRecordSubscription)
        .where(
            TenantRecordSubscription.tenant_id == tenant_id,
            TenantRecordSubscription.on_event == "schedule",
            TenantRecordSubscription.stopped_at.is_(None),
        )
        .with_for_update(skip_locked=True)
    ).all()
    look_back = timedelta(minutes=resolve(db, LOOK_BACK, tenant_id=tenant_id))
    for subscription in subscriptions:
        try:
            with db.begin_nested():
                _collect(db, subscription, now, look_back)
        except Exception:
            _log.exception("scheduled telling %s failed", subscription.id)


def _collect(db: Any, subscription: Any, now: datetime, look_back: timedelta) -> None:
    last = subscription.last_run_at
    if last is not None and now < last + timedelta(hours=subscription.every_hours):
        return
    found = kind_named(subscription.record_kind)
    if found is None or not can_be_scheduled(subscription.record_kind):
        return
    table = found[1]
    tenant_id = subscription.tenant_id
    # From the last told change, not from the clock: a save that was still open
    # then is found, and what was told is not told again.
    told_to = subscription.last_change_at or subscription.created_at
    floor = max(told_to - look_back, subscription.created_at)
    mine = (
        TenantRecordSend.tenant_id == tenant_id,
        TenantRecordSend.subscription_id == subscription.id,
    )
    already = sa.exists().where(
        *mine,
        TenantRecordSend.record_id == table.c.id,
        sa.or_(
            TenantRecordSend.status == "waiting",  # read when it is sent
            TenantRecordSend.changed_at >= table.c.updated_at,
        ),
    )
    changed = db.execute(
        sa.select(table.c.id, table.c.updated_at).where(
            table.c.tenant_id == tenant_id, table.c.updated_at > floor, ~already
        )
    ).all()
    for record_id, changed_at in changed:
        db.add(
            TenantRecordSend(
                id=uuid4(),
                tenant_id=tenant_id,
                subscription_id=subscription.id,
                record_id=record_id,
                happened="schedule",
                occurred_at=now,
                changed_at=changed_at,
                status="waiting",
            )
        )
    if changed:
        subscription.last_change_at = max(told_to, *(at for _, at in changed))
    # what remembers a told change is kept while a run can still meet it
    db.execute(
        sa.delete(TenantRecordSend).where(
            *mine,
            TenantRecordSend.status.in_(("delivered", "failed", "dropped")),
            TenantRecordSend.changed_at < floor,
            ~_can_be_sent_again(tenant_id),
        )
    )
    subscription.last_run_at = now
    db.flush()


def _can_be_sent_again(tenant_id: UUID) -> Any:
    """A telling whose delivery is not delivered may still be sent again; the
    gate needs its row to know the subscription, so it is kept that long."""
    held = deliveries(tenant_id)
    return sa.exists().where(
        held.tenant_id == tenant_id,
        held.id == TenantRecordSend.delivery_id,
        held.state != "delivered",
    )


def states_of(kind: Any) -> set[str]:
    steps = kind.lifecycle.actions
    return {
        str(state)
        for state in (
            *(a.to for a in steps),
            *(s for a in steps for s in a.from_states),
        )
        if state
    }


def _wanted(subscription: Any, what: set[str]) -> bool:
    name = str(subscription.on_event)
    if name == "status":
        name = f"status:{subscription.to_state}"
    return name in what


class Hearing:
    """Contributed where the automations hear records; writes rows only, on the
    connection of the save that is being flushed."""

    def happened(self, connection: Any, events: Any) -> None:
        held = TenantRecordSubscription.__table__
        for kind, tenant_id, record_id, what, _ in events:
            found = connection.execute(
                sa.select(
                    held.c.id,
                    held.c.on_event,
                    held.c.to_state,
                    held.c.stopped_at,
                    held.c.address_changed_at,
                ).where(
                    held.c.tenant_id == tenant_id,
                    held.c.record_kind == kind.code,
                    sa.or_(
                        held.c.stopped_at.is_(None),
                        held.c.address_changed_at.is_not(None),
                    ),
                )
            ).all()
            if from_a_file():
                _pass_over(connection, tenant_id, kind.code, record_id, found)
                continue
            for subscription in found:
                if not _wanted(subscription, what):
                    continue
                status = "waiting"
                if subscription.stopped_at is not None:
                    if subscription.stopped_at != subscription.address_changed_at:
                        continue  # stopped by a person or by failures
                    status = UNTOLD  # counted, never sent; no row is locked
                _note(
                    connection,
                    tenant_id,
                    subscription.id,
                    record_id,
                    ",".join(sorted(what))[:200],
                    status,
                )


def _note(
    connection: Any,
    tenant_id: UUID,
    subscription_id: UUID,
    record_id: UUID,
    happened: str,
    status: str,
    changed_at: datetime | None = None,
) -> None:
    """The one place where the save itself makes a telling."""
    connection.execute(
        sa.insert(TenantRecordSend.__table__).values(
            id=uuid4(),
            tenant_id=tenant_id,
            subscription_id=subscription_id,
            record_id=record_id,
            happened=happened,
            occurred_at=datetime.now(UTC),
            changed_at=changed_at,
            status=status,
        )
    )


def _pass_over(
    connection: Any, tenant_id: UUID, kind_code: str, record_id: UUID, found: Any
) -> None:
    """A loaded change is noted as not to be sent, so that a schedule, which
    reads the rows themselves, leaves it too. A later change is told."""
    scheduled = [one for one in found if one.on_event == "schedule"]
    if not scheduled or not can_be_scheduled(kind_code):
        return
    table = kind_named(kind_code)[1]  # type: ignore[index]
    changed_at = connection.execute(
        sa.select(table.c.updated_at).where(
            table.c.tenant_id == tenant_id, table.c.id == record_id
        )
    ).scalar()
    for subscription in scheduled:
        _note(
            connection,
            tenant_id,
            subscription.id,
            record_id,
            "schedule",
            "dropped",
            changed_at,
        )


def _values(db: Any, subscription: Any, record_id: UUID) -> dict[str, object]:
    """Number, status and the ticked words as they are now; only what may
    still be sent."""
    allowed = told(subscription.record_kind)
    ticked = subscription.sent_fields.split(",")
    words = [w for w in (*ALWAYS, *ticked) if w in allowed]
    found = kind_named(subscription.record_kind)
    if found is None or not words:
        return {}
    table = found[1]
    columns = [w for w in words if isinstance(allowed[w], str)]
    row = db.execute(
        sa.select(table.c.id, *(table.c[allowed[w]] for w in columns)).where(
            table.c.id == record_id,
            table.c.tenant_id == subscription.tenant_id,
        )
    ).first()
    if row is None:
        return {}
    out: dict[str, object] = dict(zip(columns, row[1:], strict=True))
    scope = SimpleNamespace(tenant_id=subscription.tenant_id)
    for word in words:
        if word not in out:
            out[word] = allowed[word](db, scope, [record_id], None).get(record_id)
    return {
        word: value
        if value is None or isinstance(value, bool | int | str)
        else str(value)
        for word, value in out.items()
    }


def _send(db: Any, tenant_id: UUID, send: Any, subscription: Any) -> None:
    from dotmac_integration.execution import enqueue_delivery
    from dotmac_integration.tasks import queue_delivery

    bound = bindings(tenant_id)
    binding_id = db.scalar(
        sa.select(bound.id).where(
            bound.tenant_id == tenant_id,
            bound.installation_id == subscription.connection_id,
            bound.capability_id == TELL,
            bound.state == "enabled",
        )
    )
    if binding_id is None:  # the connection is off; it waits
        return
    delivery, new = enqueue_delivery(
        db,
        installation_id=subscription.connection_id,
        capability_binding_id=binding_id,
        event_type=EVENT,
        idempotency_key=f"tell:{send.id}",
        payload={
            "id": str(send.id),
            "kind": subscription.record_kind,
            "record_id": str(send.record_id),
            "events": send.happened.split(","),
            "occurred_at": send.occurred_at.isoformat(),
            "fields": _values(db, subscription, send.record_id),
        },
        tenant_id=tenant_id,
    )
    if new:
        queue_delivery(db, tenant_id=tenant_id, delivery_id=delivery.id)
    send.delivery_id, send.status = delivery.id, "sent"


def _ended(db: Any, tenant_id: UUID, send: Any, subscription: Any) -> None:
    """Count how a handed-over send ended; stop after too many failures."""
    from dotmac_integration.outside import note

    delivery = db.get(deliveries(tenant_id), send.delivery_id)
    state = None if delivery is None else delivery.state
    if state == "delivered":
        send.status, subscription.failures = "delivered", 0
        return
    if delivery is not None and delivery.error_code == "not_sent":
        send.status = "dropped"  # a person's decision, not a failure
        return
    if delivery is not None and state not in ("dead_letter", "reconciliation_required"):
        return
    send.status = "failed"
    if delivery is not None and delivery.error_code == "database_restored":
        return  # nobody knows after a restore; not the connection's fault
    subscription.failures += 1
    if subscription.stopped_at is None and subscription.failures >= resolve(
        db, STOP_AFTER, tenant_id=tenant_id
    ):
        subscription.stopped_at = datetime.now(UTC)
        if delivery is not None:
            note(
                db,
                tenant_id=tenant_id,
                binding_id=delivery.capability_binding_id,
                kind="action",
                code="subscription_stopped",
            )


def tell_waiting(db: Any, tenant_id: UUID, keep_days: int) -> None:
    """One pass: hand over what waits, take in how the earlier ones ended and
    clear what ended long ago."""
    _collect_scheduled(db, tenant_id, datetime.now(UTC))
    for status, step in (("sent", _ended), ("waiting", _send)):
        rows = db.execute(
            sa.select(TenantRecordSend, TenantRecordSubscription)
            .join(
                TenantRecordSubscription,
                TenantRecordSubscription.id == TenantRecordSend.subscription_id,
            )
            .where(
                TenantRecordSend.tenant_id == tenant_id,
                TenantRecordSend.status == status,
            )
            .order_by(TenantRecordSend.occurred_at)
            .limit(_BATCH)
            .with_for_update(skip_locked=True)
        ).all()
        for send, subscription in rows:
            if step is _send and subscription.stopped_at is not None:
                send.status = "dropped"
                continue
            try:
                with db.begin_nested():
                    step(db, tenant_id, send, subscription)
            except Exception:
                _log.exception("telling %s failed", send.id)
        db.flush()
    db.execute(
        sa.delete(TenantRecordSend).where(
            TenantRecordSend.tenant_id == tenant_id,
            TenantRecordSend.status.in_(("delivered", "failed", "dropped")),
            TenantRecordSend.happened != "schedule",  # cleared by its schedule
            ~_can_be_sent_again(tenant_id),
            TenantRecordSend.occurred_at
            < datetime.now(UTC) - timedelta(days=keep_days),
        )
    )
