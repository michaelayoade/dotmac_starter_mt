"""Outbox relay worker (WS3 slice 2, PR 3) — the separate polling process.

Drains the outbox by repeatedly claiming a batch and delivering each event, with
**strict separation of connections** (Michael's caution): the *dispatcher*
connection only ever calls the claim/settle functions; any delivery-time product
read uses a **separately created tenant-scoped connection** whose RLS context is
restored to the event's own tenant. The dispatcher credential never performs a
tenant business read.

Delivery goes through a `DeliveryTransport` (a Protocol — the concrete transport
is product-supplied); `LoggingTransport` is a trivial reference. Guarantees
**at-least-once** with one active claim per lease.

Transaction-authority contract: this module NEVER constructs an engine or a
sessionmaker — it RECEIVES session factories (a dispatcher factory + a
tenant-scoped factory) and a transport. The runnable entrypoint
(`messaging.relay_process`) builds the engines and installs signal handlers.

Submodule-only: `from dotmac_kernel.messaging.worker import ...`.
"""

from __future__ import annotations

import inspect
import logging
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence, Set
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Protocol, TypeGuard
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from dotmac_kernel.delivery import (
    DEFERRED_OUTSIDE_PAUSED,
    DeliveryDeferred,
    DeliveryTerminal,
)
from dotmac_kernel.file_origin import loading_a_file
from dotmac_kernel.messaging.models import OutboxEvent
from dotmac_kernel.messaging.relay import (
    ClaimedEvent,
    RelayPolicy,
    claim_batch,
    claim_batch_by_type,
    deferral_dead_letters,
    failing_said,
    failure_dead_letters,
    parse_failing,
    record_dead_letter,
    record_deferral,
    record_failure,
    record_success,
)
from dotmac_kernel.monitoring import events
from dotmac_kernel.monitoring.metrics import failed
from dotmac_kernel.notice_road import delivering

logger = logging.getLogger("dotmac_kernel.messaging.worker")

SessionFactory = Callable[[], Session]


class DeliveryTransport(Protocol):
    """Delivers one outbox event to its destination. Raises on failure (the
    worker then backs off / dead-letters); raises `DeliveryDeferred` for a hold,
    which reschedules without charging an attempt; raises `DeliveryTerminal` to
    dead-letter at once with no retry (K-8). `tenant_db` is a tenant-scoped
    session already RLS-restored to `event.tenant_id` — use it for any product read the
    delivery needs; most transports deliver the payload and ignore it."""

    def deliver(self, event: ClaimedEvent, tenant_db: Session) -> None: ...


class HoldingTransport(DeliveryTransport, Protocol):
    """A transport of held events: told which handlers may not have one yet."""

    def deliver(
        self,
        event: ClaimedEvent,
        tenant_db: Session,
        *,
        waiting: Set[str] | None = None,
    ) -> None: ...


def _takes_waiting(transport: DeliveryTransport) -> TypeGuard[HoldingTransport]:
    try:
        inspect.signature(transport.deliver).bind(None, None, waiting=frozenset())
    except (TypeError, ValueError):
        return False
    return True


class DeadLetterAware(Protocol):
    """Optional second half of a transport (K-8): told, in a tenant-scoped
    session, that the event is about to be dead-lettered, so the product state
    the event stands for can be put in its terminal state too (a dispatch goes
    `dead`). Must be idempotent. A transport without it simply gets no call.

    The worker runs it and commits BEFORE settling the outbox row dead. If it
    fails, the outbox row is NOT settled (the lease is left to expire and the
    event is reclaimed), so the two can never disagree with the outbox row dead
    and the product state still live."""

    def dead_letter(self, event: ClaimedEvent, tenant_db: Session) -> None: ...


class LoggingTransport:
    """A reference transport: logs the event and succeeds. For the lab/tests; real
    deployments supply their own (HTTP webhook, bus, …)."""

    def deliver(self, event: ClaimedEvent, tenant_db: Session) -> None:
        logger.info("relay delivered %s (%s)", event.id, event.event_type)


def _mark_dead(
    *,
    tenant_session_factory: SessionFactory,
    transport: DeliveryTransport,
    event: ClaimedEvent,
) -> bool:
    """Run the transport's optional `dead_letter` in a fresh tenant-scoped
    session and commit. True when it is safe to settle the outbox row dead."""
    hook = getattr(transport, "dead_letter", None)
    if hook is None:
        return True
    tenant_db = tenant_session_factory()
    try:
        tenant_db.execute(
            text("SELECT set_config('app.current_tenant', :t, true)"),
            {"t": str(event.tenant_id)},
        )
        with loading_a_file(_from_file(tenant_db, event.id)):
            hook(event, tenant_db)
            tenant_db.commit()
        return True
    except Exception as exc:  # leave the lease; the event is reclaimed
        tenant_db.rollback()
        logger.error(
            "relay could not mark %s dead (%s); leaving the lease to expire",
            event.id,
            type(exc).__name__,
        )
        return False
    finally:
        tenant_db.close()


def _completion_state(
    *,
    tenant_session_factory: SessionFactory,
    transport: DeliveryTransport,
    event: ClaimedEvent,
) -> str | None:
    """Ask a transport that records completions (`completion_state`) where an
    event stands. "incomplete" for one that does not; None if asking failed."""
    hook = getattr(transport, "completion_state", None)
    if hook is None:
        return "incomplete"
    try:
        tenant_db = tenant_session_factory()
        try:
            tenant_db.execute(
                text("SELECT set_config('app.current_tenant', :t, true)"),
                {"t": str(event.tenant_id)},
            )
            return str(hook(event, tenant_db))
        finally:
            tenant_db.rollback()
            tenant_db.close()
    except Exception as exc:
        logger.error(
            "relay could not read completion of %s (%s)", event.id, type(exc).__name__
        )
        return None


def _from_file(tenant_db: Session, event_id: UUID) -> bool:
    """Whether a load queued this event."""
    found = select(OutboxEvent.from_a_file).where(OutboxEvent.id == event_id)
    return tenant_db.scalar(found) is True


def _happened(
    tenant_db: Session, event_id: UUID, payload: Mapping[str, object]
) -> Callable[[], datetime | None]:
    """Read only when a handler asks: most raise no message. A timer's event is
    written when it is planned, so it happened when it fell due."""

    def read() -> datetime | None:
        due = payload.get("due_at") if "timer_id" in payload else None
        if isinstance(due, str):
            at = datetime.fromisoformat(due)
            return at if at.tzinfo else at.replace(tzinfo=UTC)
        at = tenant_db.scalar(
            select(OutboxEvent.created_at).where(OutboxEvent.id == event_id)
        )
        if at is None or at.tzinfo is not None:
            return at
        return at.replace(tzinfo=UTC)

    return read


def _deliver_one(
    *,
    dispatcher_db: Session,
    tenant_session_factory: SessionFactory,
    transport: DeliveryTransport,
    event: ClaimedEvent,
    worker_id: str,
    policy: RelayPolicy,
) -> None:
    # The typed claim charges an attempt when it takes over an expired lease
    # (0038). At the limit the event is not run again. It is settled `sent` if
    # every handler had completed, left leased while one is still running, and
    # dead-lettered otherwise.
    if event.attempts >= policy.max_attempts:
        state = _completion_state(
            tenant_session_factory=tenant_session_factory,
            transport=transport,
            event=event,
        )
        if state == "completed":
            record_success(
                dispatcher_db,
                event_id=event.id,
                worker_id=worker_id,
                attempts=event.attempts,
            )
            dispatcher_db.commit()
            return
        if state != "incomplete":
            return
        logger.error("relay dead-lettering %s: attempts exhausted", event.id)
        if _mark_dead(
            tenant_session_factory=tenant_session_factory,
            transport=transport,
            event=event,
        ):
            record_dead_letter(
                dispatcher_db,
                event_id=event.id,
                worker_id=worker_id,
                attempts=event.attempts,
                error="attempts exhausted: the delivery lease expired",
            )
            dispatcher_db.commit()
        return
    # A FRESH tenant-scoped connection, RLS context restored to THIS event's
    # tenant — never the dispatcher connection.
    tenant_db = tenant_session_factory()
    delivered = False
    try:
        tenant_db.execute(
            text("SELECT set_config('app.current_tenant', :t, true)"),
            {"t": str(event.tenant_id)},
        )
        with loading_a_file(_from_file(tenant_db, event.id)):
            with delivering(_happened(tenant_db, event.id, event.payload)):
                transport.deliver(event, tenant_db)
            tenant_db.commit()
        delivered = True
    except DeliveryDeferred as hold:
        # A hold (e.g. a mail gate), not a failure: reschedule without charging
        # a relay attempt, bounded by `policy.max_deferrals` (K-4).
        tenant_db.rollback()
        logger.info("relay delivery deferred for %s", event.id)
        if (
            hold.reason != DEFERRED_OUTSIDE_PAUSED
            and deferral_dead_letters(event.deferrals, policy)
        ) and not _mark_dead(
            tenant_session_factory=tenant_session_factory,
            transport=transport,
            event=event,
        ):
            return
        record_deferral(
            dispatcher_db,
            event_id=event.id,
            worker_id=worker_id,
            attempts=event.attempts,
            deferrals=event.deferrals,
            reason=hold.reason,
            retry_after=hold.retry_after,
            policy=policy,
        )
        dispatcher_db.commit()
    except DeliveryTerminal as verdict:
        # The transport says this must NOT be retried (K-8: e.g. an unknown
        # provider outcome that a retry could double-send). Dead-letter now.
        tenant_db.rollback()
        logger.warning("relay delivery terminal for %s", event.id)
        if not _mark_dead(
            tenant_session_factory=tenant_session_factory,
            transport=transport,
            event=event,
        ):
            return
        record_dead_letter(
            dispatcher_db,
            event_id=event.id,
            worker_id=worker_id,
            attempts=event.attempts,
            error=f"terminal: {verdict.reason}",
        )
        dispatcher_db.commit()
    except Exception as exc:  # any delivery failure retries / dead-letters
        tenant_db.rollback()
        logger.warning("relay delivery failed for %s: %r", event.id, exc)
        if failure_dead_letters(event.attempts, policy) and not _mark_dead(
            tenant_session_factory=tenant_session_factory,
            transport=transport,
            event=event,
        ):
            return
        record_failure(
            dispatcher_db,
            event_id=event.id,
            worker_id=worker_id,
            attempts=event.attempts,
            error=repr(exc),
            policy=policy,
        )
        dispatcher_db.commit()
    finally:
        tenant_db.close()

    if delivered:
        record_success(
            dispatcher_db,
            event_id=event.id,
            worker_id=worker_id,
            attempts=event.attempts,
        )
        dispatcher_db.commit()


def _deliver_owed(
    *,
    dispatcher_db: Session,
    tenant_session_factory: SessionFactory,
    transport: DeliveryTransport,
    event: ClaimedEvent,
    worker_id: str,
    policy: RelayPolicy,
    waiting: Set[str],
) -> None:
    """A held event: the handlers that may have it run (each once, by its own
    completion record), and it is put back to wait for the others. Neither an
    attempt nor a deferral is charged, so waiting never kills it. A listener
    that fails is counted on the row until a pass succeeds: the health page
    shows how often and since when."""
    from dotmac_kernel.module_absence import DELIVER  # it imports this package

    tenant_db = tenant_session_factory()
    retry_after: float | None = policy.max_defer_seconds
    failing = parse_failing(event.last_error)
    try:
        tenant_db.execute(
            text("SELECT set_config('app.current_tenant', :t, true)"),
            {"t": str(event.tenant_id)},
        )
        with loading_a_file(_from_file(tenant_db, event.id)):
            with delivering(_happened(tenant_db, event.id, event.payload)):
                if not _takes_waiting(transport):  # tried again, as any failure
                    raise TypeError("this transport takes no held events")
                transport.deliver(event, tenant_db, waiting=waiting)
            tenant_db.commit()
        failing = None
    except DeliveryDeferred as hold:  # a handler's own "not now"
        tenant_db.rollback()
        retry_after = hold.retry_after
    except Exception as exc:  # tried again soon; the others still wait
        tenant_db.rollback()
        logger.warning("relay held delivery of %s: %r", event.id, exc)
        retry_after = None
        times, since = failing[:2] if failing else (0, datetime.now(UTC))
        failing = (times + 1, since, type(exc).__name__)
    finally:
        tenant_db.close()
    # An administrator's "deliver" stays on the row.
    chosen = DELIVER in (event.last_error or "")
    reason = DELIVER if chosen else "held: a module it is also for is not ready"
    if failing:
        reason += failing_said(*failing)
    record_deferral(
        dispatcher_db,
        event_id=event.id,
        worker_id=worker_id,
        attempts=event.attempts,
        deferrals=0,
        reason=reason,
        retry_after=retry_after,
        policy=policy,
    )
    dispatcher_db.commit()


def _deliver_batch(
    claimed: list[ClaimedEvent],
    *,
    dispatcher_db: Session,
    tenant_session_factory: SessionFactory,
    transport: DeliveryTransport,
    worker_id: str,
    policy: RelayPolicy,
    held: Mapping[str, Set[str]] | None = None,
) -> int:
    dispatcher_db.commit()  # make the lease durable before delivering
    for event in claimed:
        if held and event.event_type in held:
            _deliver_owed(
                dispatcher_db=dispatcher_db,
                tenant_session_factory=tenant_session_factory,
                transport=transport,
                event=event,
                worker_id=worker_id,
                policy=policy,
                waiting=held[event.event_type],
            )
            continue
        _deliver_one(
            dispatcher_db=dispatcher_db,
            tenant_session_factory=tenant_session_factory,
            transport=transport,
            event=event,
            worker_id=worker_id,
            policy=policy,
        )
    return len(claimed)


def _write_backlog_age() -> None:
    """For a relay that runs inside a job: how long the oldest event has waited,
    zero included, at the end of each run, so that nobody has to schedule it. A
    relay process writes its own. It measures, so it never raises."""
    if not events.relay_metrics_enabled():
        return
    try:
        from dotmac_kernel.messaging.relay_process import oldest_pending_age
        from dotmac_kernel.session_runtime import resolve_database_runtime

        events.oldest_pending(
            oldest_pending_age(resolve_database_runtime(), stop=threading.Event())
        )
    except Exception as error:
        failed(error)


@contextmanager
def _measured_run() -> Iterator[None]:
    outermost = False
    try:
        with events.relay_pass() as outermost:
            yield
    finally:
        if outermost:
            _write_backlog_age()


def run_once(
    *,
    dispatcher_db: Session,
    tenant_session_factory: SessionFactory,
    transport: DeliveryTransport,
    worker_id: str,
    policy: RelayPolicy = RelayPolicy(),
) -> int:
    """Claim one batch of EVERY event type and deliver each event. Returns the
    number claimed. A consumer of specific types uses `run_once_by_type`."""
    with _measured_run():
        return _deliver_batch(
            claim_batch(dispatcher_db, worker_id=worker_id, policy=policy),
            dispatcher_db=dispatcher_db,
            tenant_session_factory=tenant_session_factory,
            transport=transport,
            worker_id=worker_id,
            policy=policy,
        )


def run_once_by_type(
    *,
    dispatcher_db: Session,
    tenant_session_factory: SessionFactory,
    transport: DeliveryTransport,
    worker_id: str,
    event_types: Sequence[str],
    policy: RelayPolicy = RelayPolicy(),
    held: Mapping[str, Set[str]] | None = None,
) -> int:
    """Claim one batch of ONLY the named event types and deliver each event.
    An event of a ``held`` type goes to the handlers it does not name, and
    stays waiting.

    `event_types` is required and non-empty (`claim_batch_by_type` refuses an
    empty list), so there is no spelling in which a missing list claims every
    type. Prerequisite `outbox_typed_claim.v1`."""
    with _measured_run():
        return _deliver_batch(
            claim_batch_by_type(
                dispatcher_db,
                worker_id=worker_id,
                event_types=event_types,
                policy=policy,
            ),
            dispatcher_db=dispatcher_db,
            tenant_session_factory=tenant_session_factory,
            transport=transport,
            worker_id=worker_id,
            policy=policy,
            held=held,
        )


def _poll(
    *,
    dispatcher_session_factory: SessionFactory,
    stop: threading.Event,
    poll_interval: float,
    worker_id: str,
    once: Callable[[Session], int],
) -> None:
    logger.info("relay worker %s starting", worker_id)
    while not stop.is_set():
        dispatcher_db = dispatcher_session_factory()
        try:
            claimed = once(dispatcher_db)
        finally:
            dispatcher_db.close()
        if claimed == 0:
            stop.wait(poll_interval)  # interruptible idle sleep
    logger.info("relay worker %s stopped", worker_id)


def run_forever(
    *,
    dispatcher_session_factory: SessionFactory,
    tenant_session_factory: SessionFactory,
    transport: DeliveryTransport,
    worker_id: str,
    stop: threading.Event,
    policy: RelayPolicy = RelayPolicy(),
    poll_interval: float = 1.0,
) -> None:
    """Poll until `stop` is set (clean shutdown), claiming every event type.
    Each iteration uses a fresh dispatcher session; an idle poll (nothing
    claimed) sleeps interruptibly."""
    _poll(
        dispatcher_session_factory=dispatcher_session_factory,
        stop=stop,
        poll_interval=poll_interval,
        worker_id=worker_id,
        once=lambda db: run_once(
            dispatcher_db=db,
            tenant_session_factory=tenant_session_factory,
            transport=transport,
            worker_id=worker_id,
            policy=policy,
        ),
    )


def run_forever_by_type(
    *,
    dispatcher_session_factory: SessionFactory,
    tenant_session_factory: SessionFactory,
    transport: DeliveryTransport,
    worker_id: str,
    stop: threading.Event,
    event_types: Sequence[str],
    policy: RelayPolicy = RelayPolicy(),
    poll_interval: float = 1.0,
) -> None:
    """`run_forever` over only the named event types (required, non-empty).
    Prerequisite `outbox_typed_claim.v1`."""
    _poll(
        dispatcher_session_factory=dispatcher_session_factory,
        stop=stop,
        poll_interval=poll_interval,
        worker_id=worker_id,
        once=lambda db: run_once_by_type(
            dispatcher_db=db,
            tenant_session_factory=tenant_session_factory,
            transport=transport,
            worker_id=worker_id,
            event_types=event_types,
            policy=policy,
        ),
    )


__all__ = [
    "DeadLetterAware",
    "DeliveryTransport",
    "LoggingTransport",
    "SessionFactory",
    "run_forever",
    "run_forever_by_type",
    "run_once",
    "run_once_by_type",
]
