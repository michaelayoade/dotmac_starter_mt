"""The application's event handlers, and the transport that runs them.

An application declares which functions consume which outbox event types in an
`EventHandlerRegistry` and binds it on its assembly:

    ProductAssemblySpec(
        providers={EVENT_HANDLERS_PROVIDER_KEY: registry}, ...
    )

`dotmac_kernel.messaging.relay_process` claims ONLY the registered types and
delivers them through `HandlerTransport`, a `DeliveryTransport` for the existing
relay worker. Attempts, backoff, deferral and dead-lettering stay with the
worker; this module adds no queue and no retry policy.

A module that consumes one of its event types with its own claimer declares it
in `ModuleManifest.claimed_event_types`; the relay refuses to start with a
handler for such a type.

## Contract for a handler

`handle(event, tenant_db)`; `tenant_db` is RLS-restored to the event's tenant.
Delivery is at least once and `event.id` is stable across redeliveries.

By default the transport runs each handler in its own transaction and records
its completion, keyed on (handler name, event id), in the kernel idempotency
ledger IN THAT SAME TRANSACTION. A handler that completed is not run again when
another handler of the same event fails. Such a handler must not commit or roll
back. Effects outside the database still need `event.id` as their own
idempotency key.

A handler that commits for itself (for example
`delivery_relay.DispatchRelayTransport`) declares `manages_transaction=True`.
It must then be the only handler of its event type and be idempotent itself.

Before each handler the transport takes an advisory lock on (handler name,
event id), held for that handler's first transaction, so one handler never runs
twice at once for one event.

A handler must:

* finish inside the relay's lease (`OUTBOX_RELAY_LEASE_SECONDS`), and the
  process supervisor's stop grace must be longer than the longest handler;
* raise `DeliveryDeferred` when a system it depends on is down. Any other
  exception is charged as an attempt and eventually dead-letters the event.

A handler that manages its own transaction gets its completion record written
after it returns, in a second transaction, and its lock covers only its first
transaction. At the attempt limit its event can therefore be dead-lettered
although its work committed (a crash or a failed write before the record), or
while it is still in a later transaction.

A handler name is a persisted key: renaming one re-runs it for events still
being retried.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Set
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Final
from uuid import UUID

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from dotmac_kernel.contributions import handler_switch, switch_on, switched_by
from dotmac_kernel.delivery import DeliveryDeferred, DeliveryTerminal
from dotmac_kernel.idempotency import execute_once
from dotmac_kernel.idempotency_models import IdempotencyRecord
from dotmac_kernel.messaging.relay import ClaimedEvent
from dotmac_kernel.settings_models import DomainSetting

logger = logging.getLogger("dotmac_kernel.messaging.handlers")

#: `ProductAssemblySpec.providers` key holding the `EventHandlerRegistry`.
EVENT_HANDLERS_PROVIDER_KEY: Final[str] = "outbox.event_handlers"

_SCOPE_PREFIX: Final[str] = "outbox:"
_NAME_RE = re.compile(r"^[a-z][a-z0-9_.:-]{0,99}$")

EventHandlerFunction = Callable[[ClaimedEvent, Session], None]


class EventHandlerRegistrationError(ValueError):
    """A handler registration is malformed, duplicated or not allowed."""


class HandlerFailed(RuntimeError):
    """One or more handlers failed. Carries handler names and exception type
    names only: the text is stored on the outbox row, and a handler's own
    exception message can carry payload data."""


#: ``(db, tenant_id, task, args, dedupe_key)``: queues a declared task. The
#: module that runs tasks installs it.
TaskRoad = Callable[[Session, UUID, str, dict[str, object], str], None]
_task_road: TaskRoad | None = None


def install_task_road(road: TaskRoad) -> None:
    global _task_road
    _task_road = road


def queues(name: str, task: str) -> EventHandlerFunction:
    """The handler of an event that only queues ``task``."""

    def handle(event: ClaimedEvent, db: Session) -> None:
        if _task_road is None:
            raise HandlerFailed("no module here runs tasks")
        _task_road(
            db, event.tenant_id, task, dict(event.payload), f"event:{event.id}:{name}"
        )

    return handle


@dataclass(frozen=True, slots=True)
class EventHandler:
    """One consumer of one event type. `dead_letter` is told, in a tenant
    session, that the event is about to be dead-lettered and no completion of
    this handler is recorded; it must be idempotent and must not commit.

    With `manages_transaction=True` it may be called after your commit: check
    your own state and never overwrite a finished one."""

    name: str
    handle: EventHandlerFunction
    dead_letter: EventHandlerFunction | None = None
    manages_transaction: bool = False


class EventHandlerRegistry:
    """Event type to one or more named handlers, in registration order."""

    def __init__(self) -> None:
        self._handlers: dict[str, list[EventHandler]] = {}

    def register(self, event_type: str, handler: EventHandler) -> None:
        if not isinstance(event_type, str) or not event_type.strip():
            raise EventHandlerRegistrationError("event_type must be non-empty")
        if not _NAME_RE.fullmatch(handler.name):
            raise EventHandlerRegistrationError(
                f"handler name {handler.name!r} must be lowercase "
                "[a-z][a-z0-9_.:-]* (max 100 characters)"
            )
        existing = self._handlers.get(event_type, [])
        if any(item.name == handler.name for item in existing):
            raise EventHandlerRegistrationError(
                f"event type {event_type!r} already has a handler {handler.name!r}"
            )
        if existing and (
            handler.manages_transaction or existing[0].manages_transaction
        ):
            raise EventHandlerRegistrationError(
                f"event type {event_type!r}: a handler that manages its own "
                "transaction must be the only handler"
            )
        self._handlers.setdefault(event_type, []).append(handler)

    @property
    def event_types(self) -> tuple[str, ...]:
        return tuple(sorted(self._handlers))

    def handlers_for(self, event_type: str) -> tuple[EventHandler, ...]:
        return tuple(self._handlers.get(event_type, ()))

    @property
    def completion_scopes(self) -> tuple[str, ...]:
        """Idempotency scopes under which completion records are written."""
        return tuple(
            sorted(
                {
                    _scope(handler)
                    for handlers in self._handlers.values()
                    for handler in handlers
                }
            )
        )


def _set_tenant(db: Session, event: ClaimedEvent) -> None:
    # Transaction-local, so it is set again after every commit and rollback.
    db.execute(
        text("SELECT set_config('app.current_tenant', :t, true)"),
        {"t": str(event.tenant_id)},
    )


#: What a completion record says of an event a link's switch held back.
HELD_BACK: Final[str] = "held_back"


@dataclass(frozen=True)
class HeldBack:
    """What the row of an off link switch says. ``since`` is ``None`` when it
    was never switched on; ``unreadable``: the switch can't be read now."""

    count: int
    since: datetime | None
    unreadable: bool


def held_back(db: Session, tenant_id: UUID, domain: str, key: str) -> HeldBack | None:
    """For the page of a link's switch: ``None`` when this setting is no link's
    switch or it is on; else how many events were held back since it was
    switched off (as far as completion records are still kept). They count as
    done: nothing is made up afterwards."""
    held = switched_by(domain, key)
    if held is None:
        return None
    switch, names = held
    unreadable = False
    try:
        if switch_on(db, tenant_id, switch):
            return None
    except Exception:
        unreadable = True
        logger.warning("a link's switch can't be read: %s/%s", domain, key)
    since = db.scalar(
        select(DomainSetting.updated_at).where(
            DomainSetting.tenant_id == tenant_id,
            DomainSetting.domain == switch.domain,
            DomainSetting.key == key,
            DomainSetting.scope_kind == "tenant",
            DomainSetting.is_active.is_(True),
        )
    )
    found = select(func.count()).where(
        IdempotencyRecord.tenant_id == tenant_id,
        IdempotencyRecord.operation == HELD_BACK,
        IdempotencyRecord.scope.in_([f"{_SCOPE_PREFIX}{name}" for name in names]),
    )
    if since is not None:
        found = found.where(IdempotencyRecord.created_at >= since)
    return HeldBack(db.scalar(found) or 0, since, unreadable)


def _scope(handler: EventHandler) -> str:
    return f"{_SCOPE_PREFIX}{handler.name}"


def _try_lock(db: Session, handler: EventHandler, event: ClaimedEvent) -> bool:
    """Transaction-scoped; False while another delivery is in this handler."""
    key = func.hashtextextended(f"{_scope(handler)}:{event.id}", 0)
    return bool(db.scalar(select(func.pg_try_advisory_xact_lock(key))))


class HandlerTransport:
    """Runs every registered handler of a claimed event.

    Outcome, most important first: a `DeliveryTerminal` dead-letters the event,
    so a terminal verdict is never retried; otherwise any failure retries it
    (completed handlers are skipped next time); otherwise a `DeliveryDeferred`
    holds it.
    """

    def __init__(
        self,
        registry: EventHandlerRegistry,
        *,
        completion_retention: timedelta | Callable[[Session], timedelta] | None = None,
    ) -> None:
        self._registry = registry
        self._retention = completion_retention

    def _kept_until(self, tenant_db: Session) -> datetime | None:
        kept = self._retention
        if callable(kept):
            kept = kept(tenant_db)
        return None if kept is None else datetime.now(UTC) + kept

    def may_run(self, event_type: str, waiting: Set[str]) -> bool:
        """Whether any handler of this type is not among ``waiting``."""
        return any(
            handler.name not in waiting
            for handler in self._registry.handlers_for(event_type)
        )

    def deliver(
        self,
        event: ClaimedEvent,
        tenant_db: Session,
        waiting: Set[str] | None = None,
    ) -> None:
        """``waiting``: of a held event, the handlers that may not have it yet
        (it may be empty). The others run; each keeps its own completion, so
        none runs twice later, and one that says "never" ends for itself only:
        the event is still the others'."""
        handlers = tuple(
            handler
            for handler in self._registry.handlers_for(event.event_type)
            if handler.name not in (waiting or ())
        )
        if not handlers:
            raise HandlerFailed("no handler registered for this event type")
        failed: list[str] = []
        deferred: DeliveryDeferred | None = None
        terminal: DeliveryTerminal | None = None
        for handler in handlers:
            try:
                _set_tenant(tenant_db, event)
                self._run(handler, event, tenant_db)
                tenant_db.commit()
            except DeliveryDeferred as hold:
                tenant_db.rollback()
                deferred = deferred or hold
            except DeliveryTerminal as verdict:
                tenant_db.rollback()
                if waiting is None:
                    terminal = terminal or verdict
                    continue
                try:
                    self._end(handler, event, tenant_db, verdict.reason)
                    tenant_db.commit()
                except Exception as exc:
                    tenant_db.rollback()
                    failed.append(f"{handler.name}: {type(exc).__name__}")
            except Exception as exc:
                tenant_db.rollback()
                logger.warning(
                    "event %s handler %s failed: %s",
                    event.id,
                    handler.name,
                    type(exc).__name__,
                )
                failed.append(f"{handler.name}: {type(exc).__name__}")
        _set_tenant(tenant_db, event)
        if terminal is not None:
            raise terminal
        if failed:
            raise HandlerFailed("; ".join(failed))
        if deferred is not None:
            raise deferred

    def _run(
        self, handler: EventHandler, event: ClaimedEvent, tenant_db: Session
    ) -> None:
        if not _try_lock(tenant_db, handler, event):
            raise DeliveryDeferred(f"handler {handler.name} is still running")
        switch = handler_switch(handler.name)
        if switch is not None and not switch_on(tenant_db, event.tenant_id, switch):
            # Switched off: the event counts as done for this handler. An
            # unreadable switch raises above, and the delivery is tried again.
            self._record(handler, event, tenant_db, lambda e, d: None, HELD_BACK)
            return
        if not handler.manages_transaction:
            self._record(handler, event, tenant_db, handler.handle)
            return
        if self._completed(handler, event, tenant_db):
            return
        handler.handle(event, tenant_db)
        tenant_db.commit()
        _set_tenant(tenant_db, event)
        self._record(handler, event, tenant_db, lambda e, d: None)

    def _end(
        self,
        handler: EventHandler,
        event: ClaimedEvent,
        tenant_db: Session,
        reason: str,
    ) -> None:
        """This handler never gets the event: what it does with a dead one is
        done now, and its record says why."""
        logger.error("event %s ended for handler %s", event.id, handler.name)
        _set_tenant(tenant_db, event)

        def said(e: ClaimedEvent, db: Session) -> None:
            if handler.dead_letter is not None:
                handler.dead_letter(e, db)

        self._record(handler, event, tenant_db, said, f"ended: {reason}"[:100])

    def _record(
        self,
        handler: EventHandler,
        event: ClaimedEvent,
        tenant_db: Session,
        operation: EventHandlerFunction,
        said: str = "",
    ) -> None:
        execute_once(
            tenant_db,
            tenant_id=event.tenant_id,
            scope=_scope(handler),
            key=str(event.id),
            operation=lambda db: operation(event, db),
            operation_name=said or event.event_type,
            correlation_id=event.correlation_id,
            expires_at=self._kept_until(tenant_db),
        )

    def completion_state(self, event: ClaimedEvent, tenant_db: Session) -> str:
        """For an event at its attempt limit: "completed" (every handler has a
        completion record), "running" (one that has none holds its lock) or
        "incomplete"."""
        handlers = self._registry.handlers_for(event.event_type)
        state = "completed" if handlers else "incomplete"
        for handler in handlers:
            if self._completed(handler, event, tenant_db):
                continue
            if not _try_lock(tenant_db, handler, event):
                return "running"
            # Read again: it may have committed just before the lock was free.
            if not self._completed(handler, event, tenant_db):
                state = "incomplete"
        return state

    def dead_letter(self, event: ClaimedEvent, tenant_db: Session) -> None:
        logger.error("event %s (%s) is dead-lettering", event.id, event.event_type)
        for handler in self._registry.handlers_for(event.event_type):
            if (
                handler.dead_letter is None
                or self._completed(handler, event, tenant_db)
                or _switched_off(handler, event, tenant_db)
            ):
                continue
            handler.dead_letter(event, tenant_db)

    @staticmethod
    def _completed(handler: EventHandler, event: ClaimedEvent, db: Session) -> bool:
        return (
            db.execute(
                select(IdempotencyRecord.id).where(
                    IdempotencyRecord.tenant_id == event.tenant_id,
                    IdempotencyRecord.scope == _scope(handler),
                    IdempotencyRecord.key == str(event.id),
                )
            ).first()
            is not None
        )


def _switched_off(handler: EventHandler, event: ClaimedEvent, db: Session) -> bool:
    switch = handler_switch(handler.name)
    if switch is None:
        return False
    try:
        return not switch_on(db, event.tenant_id, switch)
    except Exception:
        return True


__all__ = [
    "HeldBack",
    "held_back",
    "TaskRoad",
    "install_task_road",
    "queues",
    "EVENT_HANDLERS_PROVIDER_KEY",
    "EventHandler",
    "EventHandlerFunction",
    "EventHandlerRegistrationError",
    "EventHandlerRegistry",
    "HandlerFailed",
    "HandlerTransport",
]
