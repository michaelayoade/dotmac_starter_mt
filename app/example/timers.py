"""The real timer behind the modules' timer ports: Durable Timers.

One place binds it. A module names its own port and knows nothing of Durable
Timers; this file turns the port's words into theirs. A module whose port has
another shape gets one more face here, over the same calls.
"""

from __future__ import annotations

from datetime import datetime

from dotmac_collections import (
    AlreadyFired,
    Canceled,
    CancelTimerV1,
    Current,
    NothingScheduled,
    Stale,
    TimerHandleV1,
    TimerIdentityV1,
    TimerRequestV1,
    TimerTriggerV1,
)
from dotmac_collections.agreeing import bind_collections_timer
from dotmac_durable_timers import (
    AcceptanceOutcome,
    CancelOutcome,
    TimerIdentity,
    TimerOutput,
    TimerTrigger,
    accept_trigger,
    cancel_timer,
    current_timer,
    schedule_timer,
)
from sqlalchemy.orm import Session

_Decision = Canceled | AlreadyFired | NothingScheduled | Stale | Current


def _theirs(identity: TimerIdentityV1) -> TimerIdentity:
    return TimerIdentity(
        identity.owner, identity.entity_kind, identity.entity_id, identity.purpose
    )


class CollectionsDurableTimer:
    """``dotmac_collections.CollectionsTimer`` over Durable Timers."""

    def schedule(self, db: Session, request: TimerRequestV1) -> TimerHandleV1:
        made = schedule_timer(
            db,
            scope=request.identity.scope,
            identity=_theirs(request.identity),
            due_at=request.due_at,
            output=TimerOutput(request.output_event_type),
            recorded_at=request.recorded_at,
            expected_source_version=request.expected_source_version,
        )
        return TimerHandleV1(
            made.timer_id,
            request.identity,
            made.generation,
            made.due_at,
            request.output_event_type,
            made.expected_source_version,
        )

    def cancel(self, db: Session, request: CancelTimerV1) -> _Decision:
        seen = request.observed_generation
        done = cancel_timer(
            db,
            scope=request.identity.scope,
            identity=_theirs(request.identity),
            observed_generation=seen,
            recorded_at=request.recorded_at,
        )
        now = done.current_generation
        if done.outcome is CancelOutcome.NOTHING_SCHEDULED or now is None:
            return NothingScheduled(seen)
        return {
            CancelOutcome.CANCELED: Canceled,
            CancelOutcome.ALREADY_FIRED: AlreadyFired,
            CancelOutcome.STALE: Stale,
        }[done.outcome](seen, now)

    def accept_trigger(
        self, db: Session, trigger: TimerTriggerV1, *, accepted_at: datetime
    ) -> _Decision:
        done = accept_trigger(
            db,
            scope=trigger.identity.scope,
            trigger=TimerTrigger(
                trigger.timer_id,
                _theirs(trigger.identity),
                trigger.generation,
                trigger.due_at,
                TimerOutput(trigger.output_event_type),
                trigger.expected_source_version,
            ),
            accepted_at=accepted_at,
        )
        seen, now = done.observed_generation, done.current_generation
        if now is None:
            return NothingScheduled(seen)
        if done.outcome is AcceptanceOutcome.CURRENT:
            return Current(seen, now, replayed=done.replayed)
        return {
            AcceptanceOutcome.STALE: Stale,
            AcceptanceOutcome.CANCELED: Canceled,
            AcceptanceOutcome.ALREADY_FIRED: AlreadyFired,
        }[done.outcome](seen, now)

    def current(self, db: Session, identity: TimerIdentityV1) -> TimerHandleV1 | None:
        found = current_timer(db, scope=identity.scope, identity=_theirs(identity))
        if found is None or found.status != "scheduled":
            return None
        return TimerHandleV1(
            found.timer_id,
            identity,
            found.generation,
            found.due_at,
            found.output.event_type,
            found.expected_source_version,
        )


def install() -> None:
    bind_collections_timer(CollectionsDurableTimer())
