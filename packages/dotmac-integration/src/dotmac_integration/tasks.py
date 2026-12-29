"""An organisation's engine, run by the app's task runner.

Three tasks, each about one row, and one job that queues what is due. The row
decides what happens and when it is tried again; a run only wakes. Each step is
its own short transaction and no transaction is open during an outside call.

Not imported by the package itself: it needs ``dotmac-durable-timers``.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_durable_timers import enqueue_task
from dotmac_kernel.app_keys import outside_paused
from dotmac_kernel.delivery import DeliveryDeferred
from dotmac_kernel.jobs import JobOutcome
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy.exc import DBAPIError

from dotmac_integration import checks
from dotmac_integration.capability_registry import capability_registry
from dotmac_integration.connector_source import connector_registry
from dotmac_integration.device_sessions import DeviceBusy, session_slot
from dotmac_integration.dispatch import (
    DispatchNotAdmitted,
    DispatchUnavailable,
    can_ask,
    invoke,
    prepare,
)
from dotmac_integration.engine_context import running_in_task
from dotmac_integration.execution import LEASE_EXPIRED_ERROR_CODE, LostClaim
from dotmac_integration.flows import (
    MAX_LAG,
    declared_flows,
    flow_settings,
    flows_of,
)
from dotmac_integration.held_calls import process_held_calls
from dotmac_integration.local import (
    apply_waiting,
    limit_lock_waits,
    lock_not_available,
    lost_to_another,
)
from dotmac_integration.messages import (
    MESSAGE_EVENT,
    apply_reports,
    expand,
    give_up,
    record,
)
from dotmac_integration.operations import release_expired_leases
from dotmac_integration.outcome_told import told
from dotmac_integration.outside import noting
from dotmac_integration.outstanding import hold, settle_answer
from dotmac_integration.patience import GIVE_UP_HOURS
from dotmac_integration.planes import (
    bindings,
    checkpoints,
    deliveries,
    installations,
    revisions,
)
from dotmac_integration.policy import DEFAULT_POLICY, ExecutionPolicy
from dotmac_integration.poll_schedule import (
    DEFAULT_MAX_WAIT_SECONDS,
    due_polling_jobs,
    record_poll_failure,
)
from dotmac_integration.polling import (
    invoke_poll,
    prepare_poll,
    record_poll_batch,
    still_current,
)
from dotmac_integration.provisioning import (
    ProvisionNotAdmitted,
    ProvisionUnavailable,
    due_provision_operations,
    invoke_provision,
    operations_of,
    prepare_provision,
    settle_provision,
)
from dotmac_integration.query_contract import (
    QueryInvocationError,
    QueryPreparationError,
    execute_prepared_query,
    prepare_query,
)
from dotmac_integration.retry import Outcome
from dotmac_integration.spi import MAX_LAG_CONFIG_KEY, PAGE_SIZE_CONFIG_KEY, QueryStatus
from dotmac_integration.task_args import (
    CheckArgs,
    PollArgs,
    ProvisionArgs,
    ReceiveArgs,
    SendArgs,
)

POLL: Final = "integration:poll"
SEND: Final = "integration:send"
PROVISION: Final = "integration:provision"
RECEIVE: Final = "integration:receive"
_BATCH: Final = 100


_LOG = logging.getLogger(__name__)


def _policy(sessions: Any, tenant_id: UUID) -> ExecutionPolicy:
    """No wait longer than a flow's default, and given up by time."""
    with sessions.transaction() as db:
        hours = resolve(db, GIVE_UP_HOURS, tenant_id=tenant_id)
    return replace(
        DEFAULT_POLICY,
        max_attempts=100_000,
        max_backoff_seconds=DEFAULT_MAX_WAIT_SECONDS,
        give_up_after_seconds=int(hours) * 3600,
    )


def queue_poll(db: Any, *, tenant_id: UUID, checkpoint_id: UUID) -> UUID:
    return enqueue_task(
        db,
        tenant_id=tenant_id,
        task=POLL,
        args=PollArgs(checkpoint_id=checkpoint_id),
        dedupe_key=f"intg.poll:{checkpoint_id}",
    )


#: Sends at once of one connection: a slow provider holds no more runners.
_SENDS_PER_CONNECTION: Final = 2


def queue_delivery(db: Any, *, tenant_id: UUID, delivery_id: UUID) -> UUID:
    """Call it in the save that enqueues the delivery."""
    held, bound = deliveries(tenant_id), bindings(tenant_id)
    connection = db.scalar(
        sa.select(bound.installation_id)
        .join(held, held.capability_binding_id == bound.id)
        .where(held.id == delivery_id, held.tenant_id == tenant_id)
    )
    slot = delivery_id.int % _SENDS_PER_CONNECTION
    return enqueue_task(
        db,
        tenant_id=tenant_id,
        task=SEND,
        args=SendArgs(delivery_id=delivery_id, slot=f"{connection}:{slot}"),
        dedupe_key=f"intg.send:{delivery_id}",
    )


def queue_provision(db: Any, *, tenant_id: UUID, operation_id: UUID) -> UUID:
    return enqueue_task(
        db,
        tenant_id=tenant_id,
        task=PROVISION,
        args=ProvisionArgs(operation_id=operation_id),
        dedupe_key=f"intg.provision:{operation_id}",
    )


def queue_receive(db: Any, *, tenant_id: UUID) -> UUID:
    """Call it in the save that holds a call. The minute job is the fallback."""
    return enqueue_task(
        db,
        tenant_id=tenant_id,
        task=RECEIVE,
        args=ReceiveArgs(),
        dedupe_key="intg.receive",
    )


def receive_callbacks(
    sessions: Any, args: ReceiveArgs, context: Any
) -> dict[str, object]:
    """Check the signatures of the waiting calls, then apply their events."""
    tenant_id = context.tenant_id
    run = process_held_calls(
        sessions.transaction, registry=connector_registry(), tenant_id=tenant_id
    )
    policy = _policy(sessions, tenant_id)
    with sessions.transaction() as db:
        apply_reports(db, tenant_id=tenant_id, limit=_BATCH)
    with sessions.transaction() as db:
        applied, set_aside = apply_waiting(
            db, tenant_id=tenant_id, policy=policy, limit=_BATCH
        )
    return {
        "accepted": run.accepted,
        "rejected": run.rejected,
        "applied": applied,
        "set_aside": set_aside,
    }


def poll(sessions: Any, args: PollArgs, context: Any) -> dict[str, object]:
    """One page of one list. The page, what it caused, its links and the list's
    new place are one save. Nothing is saved, and nothing counts as a failure,
    if the connection or the flow was switched off, or the connection changed,
    since the read began."""
    tenant_id = context.tenant_id
    registry, policy = connector_registry(), _policy(sessions, tenant_id)
    prepared, run = None, None
    longest = DEFAULT_MAX_WAIT_SECONDS
    try:
        with sessions.transaction() as db:
            held = db.get(checkpoints(tenant_id), args.checkpoint_id)
            if held is None or held.paused_as is not None or not _on(db, held):
                return {"outcome": "not_run"}
            declared, run = _run_of(db, held)
            if declared and (run is None or not run.settings["enabled"]):
                held.success_due_by = None  # off, or no longer carried
                return {"outcome": "not_run"}
            if run is not None:
                longest = run.settings["max_retry_wait_seconds"]
            prepared = prepare_poll(
                db,
                checkpoint_id=args.checkpoint_id,
                registry=registry,
                tenant_id=tenant_id,
            )
            if run is not None:
                prepared = replace(
                    prepared,
                    run_config={
                        PAGE_SIZE_CONFIG_KEY: run.settings["batch_limit"],
                        MAX_LAG_CONFIG_KEY: run.settings[MAX_LAG],
                    },
                )
        with running_in_task():
            batch = invoke_poll(prepared, registry=registry)
        with sessions.transaction() as db:
            limit_lock_waits(db)
            if _changed(db, prepared, run):
                return {"outcome": "changed"}
            result = record_poll_batch(
                db, prepared, batch, registry=capability_registry()
            )
            applied, set_aside = apply_waiting(
                db,
                tenant_id=tenant_id,
                receipt_ids=result.receipt_ids,
                policy=policy,
            )
            if run is not None:
                _next_time(db, tenant_id, args.checkpoint_id, run)
            # Read on at once, but never in a circle.
            if batch.has_more and batch.next_cursor != prepared.cursor:
                queue_poll(db, tenant_id=tenant_id, checkpoint_id=args.checkpoint_id)
    except Exception as exc:
        if lost_to_another(exc):
            raise  # the runner tries again; the list has not moved
        if lock_not_available(exc):
            return {"outcome": "busy"}  # nothing saved; the next tick reads again
        try:
            with sessions.transaction() as db:
                limit_lock_waits(db)
                if _changed(db, prepared, run) or _moved(db, tenant_id, prepared):
                    return {"outcome": "changed"}
                failure = record_poll_failure(
                    db,
                    checkpoint_id=args.checkpoint_id,
                    error=exc,
                    tenant_id=tenant_id,
                    longest_wait_seconds=longest,
                )
        except DBAPIError as busy:
            if not lock_not_available(busy):
                raise
            return {"outcome": "busy"}
        if prepared is not None:
            noting(
                sessions.transaction,
                tenant_id=tenant_id,
                binding_id=prepared.binding_id,
                kind="read",
                code=failure.failure_code,
                retry_id=args.checkpoint_id,
            )
        return {"outcome": "failed", "code": failure.failure_code}
    return {"outcome": "read", "applied": applied, "set_aside": set_aside}


def _changed(db: Any, prepared: Any, run: _Run | None) -> bool:
    """Was the connection changed, or the flow switched off, since the read
    began? Then neither its records nor its failure count."""
    if prepared is not None and not still_current(db, prepared):
        return True
    return run is not None and not run.still_on(db)


def _moved(db: Any, tenant_id: UUID, prepared: Any) -> bool:
    """Did the list start again, or move on, since this read began? Then its
    failure says nothing about the list as it stands, and doesn't pause it."""
    if prepared is None:
        return False
    held = db.get(
        checkpoints(tenant_id),
        prepared.checkpoint_id,
        with_for_update=True,
        populate_existing=True,
    )
    return held is not None and held.version != prepared.expected_version


@dataclass(frozen=True)
class _Run:
    """One declared list's settings, read once at the start of its run."""

    tenant_id: UUID
    connection_id: UUID
    flow_code: str
    settings: Mapping[str, Any]

    def still_on(self, db: Any) -> bool:
        """Was the flow left on while its page was read?"""
        return bool(
            flow_settings(db, self.tenant_id, self.connection_id, self.flow_code)[
                "enabled"
            ]
        )


def _run_of(db: Any, checkpoint: Any) -> tuple[bool, _Run | None]:
    """``(declared, run)``. ``declared``: modules declare lists for this kind of
    connection, so a list none of them names is not read."""
    tenant_id = checkpoint.tenant_id
    binding = db.get(bindings(tenant_id), checkpoint.capability_binding_id)
    connection = db.get(installations(tenant_id), binding.installation_id)
    key = connection.connector_key
    revision = (
        db.get(revisions(tenant_id), connection.current_config_revision_id)
        if connection.current_config_revision_id
        else None
    )
    config = (revision.config_json if revision else None) or {}
    from dotmac_integration.connections import capabilities_of

    held = capabilities_of(db, connection)
    wanted = (checkpoint.job_key, binding.capability_id)
    for flow in flows_of(key, config, held):
        if (flow.resource, flow.capability_id) == wanted:
            settings = flow_settings(db, tenant_id, connection.id, flow.code)
            return True, _Run(tenant_id, connection.id, flow.code, settings)
    # a list some module declares and this connection doesn't carry isn't read
    return (
        any(
            flow.connector_key == key or (flow.resource, flow.capability_id) == wanted
            for flow in declared_flows()
        ),
        None,
    )


def _next_time(db: Any, tenant_id: UUID, checkpoint_id: UUID, run: _Run) -> None:
    """After a success: when to read again, and by when it must succeed again."""
    held = db.get(checkpoints(tenant_id), checkpoint_id)
    moment = datetime.now(UTC)
    held.next_attempt_at = moment + timedelta(seconds=run.settings["interval_seconds"])
    held.success_due_by = held.next_attempt_at + timedelta(
        minutes=run.settings[MAX_LAG]
    )
    db.flush()


def _on(db: Any, checkpoint: Any) -> bool:
    """Are the list's connection and capability switched on?"""
    bound = bindings(checkpoint.tenant_id)
    connected = installations(checkpoint.tenant_id)
    query = (
        sa.select(bound.id)
        .join(connected, connected.id == bound.installation_id)
        .where(
            bound.id == checkpoint.capability_binding_id,
            bound.state == "enabled",
            connected.state == "enabled",
        )
    )
    return db.execute(query).first() is not None


def send(sessions: Any, args: SendArgs, context: Any) -> dict[str, object]:
    """One attempt of one delivery, or one question about an unknown one."""
    tenant_id = context.tenant_id
    registry, policy = connector_registry(), _policy(sessions, tenant_id)
    held = deliveries(tenant_id)
    try:
        with sessions.transaction() as db:
            delivery = db.get(held, args.delivery_id)
            if delivery is None:
                return {"outcome": "not_run"}
            asking = (
                delivery.state == "reconciliation_required"
                and delivery.error_code == LEASE_EXPIRED_ERROR_CODE
            )
            if not asking and delivery.state not in ("pending", "retryable"):
                return {"outcome": "not_run"}
            if asking and not can_ask(db, delivery, registry=registry):
                delivery.error_code = "outcome_unknown"
                if delivery.event_type == MESSAGE_EVENT:
                    give_up(
                        db,
                        delivery,
                        connector_key="",
                        reason="outcome_unknown",
                        may_have_arrived=True,
                    )
                return {"outcome": "ask_person"}
            prepared = prepare(
                db, delivery, registry=registry, policy=policy, asking=asking
            )
            message = delivery.event_type == MESSAGE_EVENT
            unsendable = None
            if message and prepared is not None:
                expanded = expand(db, prepared)
                if isinstance(expanded, Outcome):
                    unsendable = expanded
                else:
                    prepared = expanded
        if prepared is None:
            return {"outcome": "not_run"}
        if unsendable is None:
            with running_in_task():
                outcome = invoke(prepared, registry=registry)
        else:
            outcome = unsendable
        with sessions.transaction() as db:
            settled = settle_answer(
                db,
                db.get(held, args.delivery_id),
                outcome,
                prepared=prepared,
                policy=policy,
            )
            state = settled.state
            failed_code = settled.error_code
            binding_id = settled.capability_binding_id
            if message:
                record(db, settled, outcome, connector_key=prepared.connector_key)
            else:
                told(db, settled, outcome)
    except DispatchUnavailable as exc:
        with sessions.transaction() as db:
            first = hold(
                db,
                tenant_id,
                args.delivery_id,
                exc.code,
                wait=timedelta(seconds=DEFAULT_MAX_WAIT_SECONDS),
            )
        if first is not None:  # once for each reason, not at every try
            noting(
                sessions.transaction,
                tenant_id=tenant_id,
                binding_id=first,
                kind="action",
                code=exc.code,
            )
        return {"outcome": "refused"}
    except (DispatchNotAdmitted, DeliveryDeferred):
        # Deferred: a send check could not tell yet. The claim is undone.
        with sessions.transaction() as db:
            _later(db, tenant_id, args.delivery_id)
        return {"outcome": "refused"}
    except LostClaim:
        return {"outcome": "lost"}
    if state in ("dead_letter", "reconciliation_required"):
        noting(
            sessions.transaction,
            tenant_id=tenant_id,
            binding_id=binding_id,
            kind="action",
            code=failed_code or state,
            retry_id=args.delivery_id if state == "dead_letter" else None,
        )
    return {"outcome": state}


def _later(db: Any, tenant_id: UUID, delivery_id: UUID) -> None:
    """A refused send waits its turn, so that it does not stay first in line."""
    held = deliveries(tenant_id)
    db.execute(
        sa.update(held)
        .where(
            held.tenant_id == tenant_id,
            held.id == delivery_id,
            held.state.in_(("pending", "retryable")),
        )
        .values(
            next_attempt_at=datetime.now(UTC)
            + timedelta(seconds=DEFAULT_MAX_WAIT_SECONDS)
        )
    )


def provision(sessions: Any, args: ProvisionArgs, context: Any) -> dict[str, object]:
    """One unit of one provisioning operation."""
    tenant_id = context.tenant_id
    registry = connector_registry()
    try:
        with sessions.transaction() as db:
            operation = db.get(operations_of(tenant_id), args.operation_id)
            if operation is None:
                return {"outcome": "not_run"}
            bound = db.get(bindings(tenant_id), operation.capability_binding_id)
            device = db.get(installations(tenant_id), bound.installation_id)
            binding_id = bound.id
            plugin = registry.plugin(device.connector_key)
            installation_id = device.id
        # Taken before the step is claimed, so a busy device claims nothing.
        with session_slot(plugin, installation_id, "change"):
            with sessions.transaction() as db:
                operation = db.get(operations_of(tenant_id), args.operation_id)
                prepared = prepare_provision(db, operation, registry=registry)
            if prepared is None:
                return {"outcome": "not_run"}
            with running_in_task():
                result = invoke_provision(prepared, registry=registry)
            with sessions.transaction() as db:
                state = settle_provision(db, prepared=prepared, result=result).state
        if state in ("failed", "reconciliation_required"):
            noting(
                sessions.transaction,
                tenant_id=tenant_id,
                binding_id=binding_id,
                kind="action",
                code=result.error_code or state,
            )
    except DeviceBusy:
        return {"outcome": "busy"}  # the tick queues it again
    except (ProvisionUnavailable, ProvisionNotAdmitted):
        return {"outcome": "refused"}
    except LostClaim:
        return {"outcome": "lost"}
    return {"outcome": state}


def tick(sessions: Any, scope: object, context: Any) -> JobOutcome:
    """Queue what is due for one organisation and apply what waits."""
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    with sessions.transaction() as db:
        released = release_expired_leases(db, tenant_id=tenant_id)
    # Queued before applying: a slow or stuck record holds nothing else up.
    with sessions.transaction() as db:
        # The tick comes once a minute: what is due before the next is queued.
        soon = datetime.now(UTC) + timedelta(seconds=30)
        # While outside work waits nothing is queued; inside work goes on.
        held = outside_paused(db)
        jobs = (
            ()
            if held
            else due_polling_jobs(db, tenant_id=tenant_id, limit=_BATCH, now=soon)
        )
        for job in jobs:
            queue_poll(db, tenant_id=tenant_id, checkpoint_id=job.checkpoint_id)
        sends = [] if held else _due_deliveries(db, tenant_id)
        for delivery_id in sends:
            queue_delivery(db, tenant_id=tenant_id, delivery_id=delivery_id)
        operations = (
            ()
            if held
            else due_provision_operations(db, tenant_id=tenant_id, limit=_BATCH)
        )
        for operation_id in operations:
            queue_provision(db, tenant_id=tenant_id, operation_id=operation_id)
    policy = _policy(sessions, tenant_id)
    with sessions.transaction() as db:
        apply_reports(db, tenant_id=tenant_id, limit=_BATCH)
    with sessions.transaction() as db:
        applied, set_aside = apply_waiting(
            db,
            tenant_id=tenant_id,
            policy=policy,
            limit=_BATCH,
        )
    counters = {
        "released": released,
        "applied": applied,
        "set_aside": set_aside,
        "polls": len(jobs),
        "sends": len(sends),
        "provisioning": len(operations),
    }
    return JobOutcome(
        detail=", ".join(f"{name} {count}" for name, count in counters.items()),
        counters=counters,
    )


def _due_deliveries(db: Any, tenant_id: UUID) -> list[UUID]:
    """Those that may be sent now, and those to ask the other side about, of
    connections that are on."""
    held = deliveries(tenant_id)
    bound, connected = bindings(tenant_id), installations(tenant_id)
    now = datetime.now(UTC)
    place = (
        sa.func.row_number()
        .over(partition_by=connected.id, order_by=(held.created_at, held.id))
        .label("place")
    )
    due = (
        sa.select(held.id, place)
        .join(bound, bound.id == held.capability_binding_id)
        .join(connected, connected.id == bound.installation_id)
        .where(
            held.tenant_id == tenant_id,
            bound.state == "enabled",
            connected.state == "enabled",
            sa.or_(
                sa.and_(
                    held.state.in_(("pending", "retryable")),
                    sa.or_(held.next_attempt_at.is_(None), held.next_attempt_at <= now),
                ),
                sa.and_(
                    held.state == "reconciliation_required",
                    held.error_code == LEASE_EXPIRED_ERROR_CODE,
                ),
            ),
        )
    ).subquery()
    query = sa.select(due.c.id).order_by(due.c.place, due.c.id).limit(_BATCH)
    return list(db.execute(query).scalars())


class CheckNotAnswered(RuntimeError):
    """The provider was not reached; the task is tried again."""


_ASK_AGAIN: Final = (QueryStatus.TIMEOUT, QueryStatus.PROVIDER_UNAVAILABLE)


def value_check(sessions: Any, args: CheckArgs, context: Any) -> dict[str, object]:
    """Ask one waiting question of its provider and keep the answer.

    The question is read in one transaction, asked with none open, and answered
    in a second. Whatever fails is "not checked", never a good answer, and the
    log gets the kind of failure only: a message could quote the number.
    """
    tenant_id = context.tenant_id
    registry = connector_registry()
    try:
        with sessions.transaction() as db:
            question = checks.take(db, tenant_id, args.check_id)
            if question is None:
                return {"outcome": "not_run"}
            prepared = prepare_query(
                db,
                question.binding_id,
                question.payload,
                registry=registry,
                capability_registry=capability_registry(),
                runtime_policy=_policy(sessions, tenant_id),
                tenant_id=tenant_id,
            )
        with (
            running_in_task(),
            session_slot(
                registry.plugin(prepared.connector_key),
                prepared.installation_id,
                "read",
            ),
        ):
            result = execute_prepared_query(
                prepared,
                registry=registry,
                capability_registry=capability_registry(),
            )
    except DeviceBusy:
        with sessions.transaction() as db:
            checks.give_up(db, tenant_id, args.check_id, "device_busy")
        return {"outcome": "not_checked"}
    except (QueryPreparationError, QueryInvocationError, LookupError, ValueError) as e:
        _LOG.warning("value check not asked: %s", type(e).__name__)
        with sessions.transaction() as db:
            checks.give_up(db, tenant_id, args.check_id, "not_available")
        return {"outcome": "not_checked"}
    # a fault of the way there, about a person: asked again by the job's own
    # retries, the question still waiting; unanswered it is closed as not asked
    if result.status in _ASK_AGAIN and question.capability_id in getattr(
        registry.plugin(prepared.connector_key), "consent_capabilities", ()
    ):
        raise CheckNotAnswered(result.status.value)
    with sessions.transaction() as db:
        checks.finish(
            db,
            tenant_id,
            args.check_id,
            result,
            expected_name=question.expected_name,
        )
    return {"outcome": result.status.value}
