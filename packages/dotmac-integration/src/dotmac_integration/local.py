"""What an app does with a record that arrived, in the same save.

A module declares each list it takes in as a :class:`~.flows.FlowSpec`, with
its handler. The engine calls it in the transaction that keeps the record and
moves the list's place, so the record, what it caused and its link to the other
app's record (``mapping``) are saved together or not at all. Only a record of a
list whose flow is switched on is applied; the others wait.

A record its handler cannot apply is set aside and tried again; the rest of the
page goes on; it is given up after ``policy.give_up_after_seconds``. Only
connections and capabilities that are on are applied, and none of an application
whose restore mark waits for a person (``source_marks``). A handler must not commit,
and must accept an older version of a record arriving after a newer one. For a
change list of another application that is skipped here (``feed_versions``).
"""

from __future__ import annotations

import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.exc import DBAPIError

from dotmac_integration import source_marks
from dotmac_integration.execution import claim_receipt, record_receipt_outcome
from dotmac_integration.feed_versions import applied as keep_version
from dotmac_integration.feed_versions import superseded
from dotmac_integration.flows import (
    CallbackSpec,
    FlowSpec,
    RecordRefused,
    declared_callbacks,
    declared_flows,
    flow_settings,
    flows_of,
)
from dotmac_integration.mapping import lock_lists
from dotmac_integration.patience import first_failure, too_long
from dotmac_integration.planes import (
    PLATFORM,
    bindings,
    checkpoints,
    installations,
    receipts,
    revisions,
)
from dotmac_integration.policy import DEFAULT_POLICY, ExecutionPolicy
from dotmac_integration.refused import REFUSED
from dotmac_integration.retry import Outcome, OutcomeStatus, retry_delay_seconds

_WAITING: Final = ("verified", "retryable")
#: How long one call goes on applying; what is left stays waiting.
APPLY_SECONDS: Final = 60


@dataclass(frozen=True, slots=True)
class LocalRecord:
    tenant_id: UUID
    installation_id: UUID
    capability_id: str
    event_type: str
    provider_event_id: str
    payload: dict[str, object]


def flows_on(
    db: Any, tenant_id: UUID, *, paused: bool = False
) -> dict[tuple[UUID, str, str | None], FlowSpec | CallbackSpec]:
    """The flows that are on, by connection, capability and list name. Holds
    those connections until the transaction ends, so none is switched off
    between this and the save of what is applied. A connection that somebody
    else holds is left out this time; its records wait. A declared callback is
    on while its connection is, and has no list name."""
    callbacks = declared_callbacks()
    if tenant_id == PLATFORM or not (declared_flows() or callbacks):
        return {}
    connected, saved = installations(tenant_id), revisions(tenant_id)
    query = (
        sa.select(connected.id, connected.connector_key, saved.config_json)
        .join(saved, saved.id == connected.current_config_revision_id)
        .where(connected.tenant_id == tenant_id, *_on(connected, paused))
        .order_by(connected.id)
        .with_for_update(read=True, of=connected, skip_locked=True)
    )
    found: dict[tuple[UUID, str, str | None], FlowSpec | CallbackSpec] = {}
    connected_now = db.execute(query).all()
    held_apps = source_marks.stopped(db, tenant_id)
    for connection_id, key, config in connected_now:
        application = (config or {}).get("source_application")
        for callback in callbacks:
            if callback.connector_key in ("", key):
                found[connection_id, callback.capability_id, None] = callback
        bound = bindings(tenant_id)
        held = db.execute(
            sa.select(bound.capability_id).where(bound.installation_id == connection_id)
        ).scalars()
        if paused:
            continue  # nothing is read from a paused connection
        for flow in flows_of(key, config or {}, set(held)):
            settings = flow_settings(db, tenant_id, connection_id, flow.code)
            if (
                settings["enabled"]
                and application not in held_apps
                and not (
                    flow.one_connection
                    and second_sender(db, tenant_id, connection_id, flow.code)
                )
            ):
                found[connection_id, flow.capability_id, flow.resource] = flow
    return found


def _on(connected: Any, paused: bool) -> tuple[Any, ...]:
    if not paused:
        return (connected.state == "enabled",)
    return (connected.state == "disabled", connected.state_reason == "paused")


def connections_of(db: Any, tenant_id: UUID, code: str) -> set[UUID]:
    """The connections the flow ``code`` is on for now; holds nothing."""
    connected, saved = installations(tenant_id), revisions(tenant_id)
    query = (
        sa.select(connected.id, connected.connector_key, saved.config_json)
        .join(saved, saved.id == connected.current_config_revision_id)
        .where(connected.tenant_id == tenant_id, connected.state == "enabled")
    )
    found = set()
    for connection_id, key, config in db.execute(query).all():
        bound = bindings(tenant_id)
        held = db.execute(
            sa.select(bound.capability_id).where(bound.installation_id == connection_id)
        ).scalars()
        if any(
            flow.code == code
            and flow_settings(db, tenant_id, connection_id, code)["enabled"]
            for flow in flows_of(key, config or {}, set(held))
        ):
            found.add(connection_id)
    return found


def connections_of_application(db: Any, tenant_id: UUID, application: str) -> set[UUID]:
    """Every connection that reads ``application``, retired ones too."""
    connected, saved = installations(tenant_id), revisions(tenant_id)
    query = (
        sa.select(connected.id, saved.config_json)
        .join(saved, saved.id == connected.current_config_revision_id)
        .where(connected.tenant_id == tenant_id)
    )
    return {
        connection_id
        for connection_id, config in db.execute(query).all()
        if (config or {}).get("source_application") == application
    }


def read_connections(
    db: Any, tenant_id: UUID, code: str, since: datetime, *, to_the_end: bool = False
) -> set[UUID]:
    """Of ``connections_of``: those whose list was read at or after ``since``,
    is not stopped, and has nothing received from it still to be applied. What
    such a connection has said is what the other application says now.
    ``to_the_end``: and the last page read said nothing more is behind it."""
    on = connections_of(db, tenant_id, code)
    flow = next((f for f in declared_flows() if f.code == code), None)
    if not on or flow is None:
        return set()
    bound, lists = bindings(tenant_id), checkpoints(tenant_id)
    inbox = receipts(tenant_id)
    read = db.execute(
        sa.select(bound.installation_id, lists.cursor_json)
        .join(lists, lists.capability_binding_id == bound.id)
        .where(
            lists.tenant_id == tenant_id,
            bound.installation_id.in_(on),
            bound.capability_id == flow.capability_id,
            lists.job_key == flow.resource,
            lists.paused_as.is_(None),
            lists.last_success_at >= since,
        )
    ).all()
    waiting = db.execute(
        sa.select(inbox.installation_id)
        .where(
            inbox.tenant_id == tenant_id,
            inbox.installation_id.in_(on),
            inbox.job_key == flow.resource,
            inbox.state != "processed",
        )
        .distinct()
    ).scalars()
    behind = {
        row.installation_id
        for row in read
        if to_the_end and (row.cursor_json or {}).get("more")
    }
    return {row.installation_id for row in read} - set(waiting) - behind


def second_sender(db: Any, tenant_id: UUID, connection_id: UUID, code: str) -> str:
    """The application of this connection, where another connection that is on
    reads the flow ``code`` from it too; else empty."""
    connected, saved = installations(tenant_id), revisions(tenant_id)
    query = (
        sa.select(connected.id, saved.config_json)
        .join(saved, saved.id == connected.current_config_revision_id)
        .where(connected.tenant_id == tenant_id)
    )
    named = {
        found: str((config or {}).get("source_application") or "")
        for found, config in db.execute(query).all()
    }
    mine = named.get(connection_id, "")
    if not mine:
        return ""
    others = connections_of(db, tenant_id, code) - {connection_id}
    return mine if any(named.get(other) == mine for other in others) else ""


def lost_to_another(error: BaseException) -> bool:
    """The database ended this save for another one's sake; run it again."""
    if not isinstance(error, DBAPIError):
        return False
    state = getattr(error.orig, "sqlstate", None)
    return error.connection_invalidated or state in ("40001", "40P01")


def limit_lock_waits(db: Any) -> None:
    """Wait at most ten seconds for a lock until this transaction ends."""
    if db.get_bind().dialect.name == "postgresql":
        db.execute(sa.select(sa.func.set_config("lock_timeout", "10s", True)))


def lock_not_available(error: BaseException) -> bool:
    """Somebody else held a lock for longer than the limit."""
    return (
        isinstance(error, DBAPIError)
        and getattr(error.orig, "sqlstate", None) == "55P03"
    )


def apply_waiting(
    db: Any,
    *,
    tenant_id: UUID,
    receipt_ids: Sequence[UUID] | None = None,
    policy: ExecutionPolicy = DEFAULT_POLICY,
    now: datetime | None = None,
    limit: int = 500,
    seconds: float = APPLY_SECONDS,
    paused: bool = False,
) -> tuple[int, int]:
    """Apply what waits, in the caller's transaction. ``(applied, set_aside)``.

    ``receipt_ids`` are applied in the order given, which is the page's.
    ``paused``: what a paused connection took in, on a person's press; the
    ``receipt_ids`` say which.
    """
    from dotmac_kernel.transactions import conflict_savepoint

    limit_lock_waits(db)
    try:
        with db.begin_nested():
            on = flows_on(db, tenant_id, paused=paused)
    except DBAPIError as exc:
        if not lock_not_available(exc):
            raise
        return 0, 0  # a connection is being changed; the next run applies
    if not on:
        return 0, 0
    moment = now or datetime.now(UTC)
    inbox, bound = receipts(tenant_id), bindings(tenant_id)
    connected = installations(tenant_id)
    query = (
        sa.select(inbox, bound.capability_id)
        .join(bound, bound.id == inbox.capability_binding_id)
        .join(connected, connected.id == bound.installation_id)
        .where(
            # a pause switches the abilities off too
            *(() if paused else (bound.state == "enabled",)),
            *_on(connected, paused),
            inbox.tenant_id == tenant_id,
            inbox.state.in_(_WAITING),
            sa.or_(inbox.next_attempt_at.is_(None), inbox.next_attempt_at <= moment),
            sa.or_(
                *(
                    sa.and_(
                        inbox.installation_id == connection_id,
                        bound.capability_id == capability_id,
                        inbox.job_key == name,
                    )
                    for connection_id, capability_id, name in on
                )
            ),
        )
        .order_by(inbox.received_at, inbox.id)
        .limit(limit)
        .with_for_update(of=inbox, skip_locked=True)
    )
    if paused and receipt_ids is None:
        return 0, 0  # never by itself
    if receipt_ids is not None:
        query = query.where(inbox.id.in_(list(receipt_ids)))
    found = db.execute(query).all()
    if receipt_ids is not None:
        place = {receipt_id: at for at, receipt_id in enumerate(receipt_ids)}
        found = sorted(found, key=lambda row: place[row[0].id])

    if not found:
        return 0, 0
    # Before the first lock: a change somebody left open costs seconds.
    limit_lock_waits(db)
    try:
        with db.begin_nested():
            lock_lists(
                db,
                tenant_id,
                [
                    (receipt.installation_id, kind)
                    for receipt, capability_id in found
                    for kind in on[
                        receipt.installation_id, capability_id, receipt.job_key
                    ].record_kinds
                ],
            )
    except DBAPIError as exc:
        if not lock_not_available(exc):
            raise
        return 0, 0  # nothing was tried; the next run applies them
    if db.get_bind().dialect.name == "postgresql":
        # One stuck statement costs its record, not the run.
        db.execute(
            sa.select(sa.func.set_config("statement_timeout", f"{int(seconds)}s", True))
        )

    applied = set_aside = 0
    stop_at = time.monotonic() + seconds
    for receipt, capability_id in found:
        if time.monotonic() >= stop_at:
            break
        record = LocalRecord(
            tenant_id=tenant_id,
            installation_id=receipt.installation_id,
            capability_id=capability_id,
            event_type=receipt.event_type,
            provider_event_id=receipt.provider_event_id,
            payload=dict(receipt.payload_json or {}),
        )
        try:
            with conflict_savepoint(db):
                verdict = source_marks.check(db, record, receipt.received_at)
                if verdict is source_marks.Verdict.HELD:
                    continue  # as it arrived, until a person confirms
                claim_receipt(receipt)
                flow = on[receipt.installation_id, capability_id, receipt.job_key]
                if verdict is source_marks.Verdict.APPLY and not superseded(
                    db, record, receipt.received_at
                ):
                    flow.apply(db, record)
                    keep_version(db, record, receipt.received_at)
                record_receipt_outcome(
                    receipt, Outcome(status=OutcomeStatus.SUCCEEDED), policy=policy
                )
                if tenant_id != PLATFORM:
                    receipt.first_failed_at = None
                db.flush()
        except Exception as exc:
            if lost_to_another(exc):
                raise
            db.refresh(receipt)
            claim_receipt(receipt)
            refused = isinstance(exc, RecordRefused)
            record_receipt_outcome(
                receipt,
                Outcome(
                    status=OutcomeStatus.RETRYABLE,
                    error_code=REFUSED if refused else "apply_failed",
                    # The owner's own sentence, or the type only: any other message
                    # can carry the record.
                    error_detail=str(exc) if refused else type(exc).__name__,
                ),
                policy=policy,
            )
            if tenant_id != PLATFORM:
                first = first_failure(receipt, moment)
                receipt.first_failed_at = first
                if too_long(first, moment, policy):
                    receipt.state = "dead_letter"
            if receipt.state == "retryable":
                delay = retry_delay_seconds(receipt.attempt_count, None, policy=policy)
                receipt.next_attempt_at = moment + timedelta(seconds=delay)
            db.flush()
            set_aside += 1
        else:
            applied += 1
    return applied, set_aside
