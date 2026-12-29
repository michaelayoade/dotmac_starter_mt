"""``JobDispatchTransport``: the relay transport for ``durable_timers.job_due.v1``.

A due job becomes a run. In ONE tenant-RLS transaction the current generation is
accepted (at most once), a ``kind='job'`` run is queued and the next generation
is armed. No module code runs here: the handler runs in a child process, by the
same route as a task. While an earlier run of the job has not ended the
generation is skipped.

A failure to queue is retried and finally dead-lettered by the kernel relay;
``dead_letter`` records it. The handler's own failures are the run's, see
``job_runs``.

The module reads no clock: ``clock`` is injected.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime

from dotmac_kernel.audit_record import job_run
from dotmac_kernel.delivery import DeliveryTerminal
from dotmac_kernel.messaging.relay import ClaimedEvent
from dotmac_kernel.planes import ModulePlane
from sqlalchemy.orm import Session

from dotmac_durable_timers.health import JobDeadLetter, JobHealthSink
from dotmac_durable_timers.job_runs import (
    AUDIT_ACTION_DEAD_LETTER,
    InvalidJobResult,
    audit_dead_letter,
    idempotency_key,
)
from dotmac_durable_timers.jobs import (
    JOB_DUE_EVENT,
    JOB_ENTITY_KIND,
    JOB_PURPOSE,
    OUTCOME_DEAD_LETTER,
    OUTCOME_SKIPPED_PAUSED,
    JobCatalogue,
    JobEntry,
    arm,
    ensure_state,
    get_state,
    record_run,
)
from dotmac_durable_timers.limits import RunnerSettings
from dotmac_durable_timers.organisations import Organisations
from dotmac_durable_timers.planes import PLATFORM, plane_of
from dotmac_durable_timers.service import (
    AcceptanceOutcome,
    TimerError,
    TimerTrigger,
    accept_trigger,
)
from dotmac_durable_timers.tasks import queue_job_run

logger = logging.getLogger("dotmac_durable_timers.dispatch")


class JobDispatchTransport:
    def __init__(
        self,
        *,
        catalogue: JobCatalogue,
        health: JobHealthSink,
        clock: Callable[[], datetime],
        organisations: Organisations | None = None,
        settings: Callable[[], RunnerSettings] = RunnerSettings,
    ) -> None:
        self._catalogue = catalogue
        self._health = health
        self._clock = clock
        self._settings = settings
        # Without a supplier the check reads through the event's own session.
        self._organisations = organisations or Organisations(None)  # type: ignore[arg-type]

    # ── helpers ─────────────────────────────────────────────────────────────

    def _resolve(self, event: ClaimedEvent) -> tuple[TimerTrigger, JobEntry]:
        if event.event_type != JOB_DUE_EVENT:
            raise DeliveryTerminal(f"unexpected event type {event.event_type!r}")
        try:
            trigger = TimerTrigger.from_payload(event.payload)
        except TimerError as exc:
            raise DeliveryTerminal(f"invalid trigger: {exc.code}") from exc
        identity = trigger.identity
        entry = self._catalogue.get(identity.owner, identity.entity_id)
        if (
            entry is None
            or identity.entity_kind != JOB_ENTITY_KIND
            or identity.purpose != JOB_PURPOSE
            # An organisation's event never starts a platform job, nor the reverse.
            or (entry.spec.plane == ModulePlane.PLATFORM)
            != (event.tenant_id == PLATFORM)
        ):
            raise DeliveryTerminal("job is not declared by any enabled module")
        return trigger, entry

    # ── DeliveryTransport ───────────────────────────────────────────────────

    def deliver(self, event: ClaimedEvent, tenant_db: Session) -> None:
        trigger, entry = self._resolve(event)
        now = self._clock()
        tenant_id = event.tenant_id
        scope = plane_of(tenant_id).scope(tenant_id)

        if tenant_id != PLATFORM and not self._organisations.is_active(
            tenant_db, tenant_id
        ):
            # An inactive tenant runs nothing and arms nothing; the event is
            # settled and the stream simply stops until the tenant is back
            # (the reconciler re-arms it then).
            logger.info("job event for inactive tenant %s settled unrun", tenant_id)
            return

        state = get_state(tenant_db, tenant_id, entry)
        if state is not None and state.dead_letter_event_id == event.id:
            # The dead-letter hook already recorded this event, so the relay is
            # only re-delivering it.
            raise DeliveryTerminal("event already dead-lettered")
        if state is not None and state.paused:
            # Settled without accepting: the generation row stays `scheduled`
            # (not lost); resume re-arms it as the next generation.
            record_run(
                tenant_db,
                tenant_id=tenant_id,
                entry=entry,
                now=now,
                generation=trigger.generation,
                outcome=OUTCOME_SKIPPED_PAUSED,
                detail=None,
            )
            return

        # The flush lies inside the job's name.
        with job_run(f"{entry.module_code}.{entry.spec.code}"):
            result = accept_trigger(
                tenant_db, scope=scope, trigger=trigger, accepted_at=now
            )
            if result.outcome is not AcceptanceOutcome.CURRENT or result.replayed:
                return  # stale / canceled / already queued: nothing to do
            queued = queue_job_run(
                tenant_db,
                tenant_id=tenant_id,
                module_code=entry.module_code,
                job_code=entry.spec.code,
                lane=entry.spec.lane,
                args={
                    "generation": trigger.generation,
                    "timer_id": str(trigger.timer_id),
                    "scheduled_for": trigger.due_at.isoformat(),
                },
            )
            if queued is None:
                logger.info(
                    "job %s.%s generation %s skipped: its last run has not ended",
                    entry.module_code,
                    entry.spec.code,
                    trigger.generation,
                )
            # The next generation, in this same transaction.
            arm(
                tenant_db,
                tenant_id=tenant_id,
                entry=entry,
                now=now,
                after=max(now, trigger.due_at),
                retention=self._settings().retention,
            )
            tenant_db.flush()

    # ── DeadLetterAware ─────────────────────────────────────────────────────

    def dead_letter(self, event: ClaimedEvent, tenant_db: Session) -> None:
        now = self._clock()
        module_code = "unknown"
        job_code = "unknown"
        generation: int | None = None
        error = "unknown"
        try:
            trigger, entry = self._resolve(event)
        except DeliveryTerminal:
            pass  # still audited and observed, without job attribution
        else:
            module_code, job_code = entry.module_code, entry.spec.code
            generation = trigger.generation
            state = ensure_state(tenant_db, event.tenant_id, entry, now=now)
            error = state.last_detail or "unknown"
            if state.dead_letter_event_id != event.id:
                state.last_outcome = OUTCOME_DEAD_LETTER
                state.last_run_at = now
                state.last_generation = generation
                state.dead_letter_event_id = event.id
                state.dead_letter_generation = generation
                state.dead_lettered_at = now
                state.updated_at = now
                tenant_db.flush()
                self._audit(
                    tenant_db, event, module_code, job_code, generation, error, now
                )
        if generation is None:
            self._audit(tenant_db, event, module_code, job_code, None, error, now)
        try:
            self._health.job_dead_lettered(
                JobDeadLetter(
                    event_id=event.id,
                    tenant_id=None if event.tenant_id == PLATFORM else event.tenant_id,
                    module_code=module_code,
                    job_code=job_code,
                    generation=generation,
                    attempts=event.attempts + event.deferrals + 1,
                    error=error,
                    observed_at=now,
                )
            )
        except Exception:
            # The audit row and the job state are the durable record. A failing
            # sink must never keep the event claimed: it would be reclaimed and
            # the handler run again every lease period.
            logger.exception(
                "health sink failed for dead-lettered event %s (job %s.%s)",
                event.id,
                module_code,
                job_code,
            )

    @staticmethod
    def _audit(
        db: Session,
        event: ClaimedEvent,
        module_code: str,
        job_code: str,
        generation: int | None,
        error: str,
        now: datetime,
    ) -> None:
        audit_dead_letter(
            db,
            tenant_id=event.tenant_id,
            event_id=event.id,
            module_code=module_code,
            job_code=job_code,
            generation=generation,
            attempts=event.attempts + event.deferrals + 1,
            error=error,
            now=now,
        )


__all__ = [
    "AUDIT_ACTION_DEAD_LETTER",
    "InvalidJobResult",
    "JobDispatchTransport",
    "idempotency_key",
]
