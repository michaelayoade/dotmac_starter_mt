"""The run of a scheduled job: calling its handler and recording what happened.

The success record is written with the handler's own effects. A failure that
will be tried again is recorded with the move that ends the attempt. A run that
failed for good is first ended as ``settling`` and then dead-lettered in its own
transaction: the state, one audit row, and one health observation.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_durable_timers.execution import WAITING, JobArgs
from dotmac_durable_timers.health import JobDeadLetter, JobHealthSink
from dotmac_durable_timers.jobs import (
    OUTCOME_DEAD_LETTER,
    OUTCOME_FAILED,
    OUTCOME_OK,
    OUTCOME_SKIPPED_PAUSED,
    JobCatalogue,
    JobEntry,
    JobOutcome,
    JobRunContext,
    ensure_state,
    get_state,
    record_run,
)
from dotmac_durable_timers.limits import Retention
from dotmac_durable_timers.planes import PLATFORM, plane_of
from dotmac_durable_timers.tasks import TaskSessions

logger = logging.getLogger("dotmac_durable_timers.job_runs")

AUDIT_ACTION_DEAD_LETTER = "durable_timers.job.dead_letter"


class InvalidJobResult(TypeError):
    """A handler returned something other than a ``JobOutcome``."""


def idempotency_key(entry: JobEntry, tenant_id: object, generation: int) -> str:
    who = "platform" if tenant_id == PLATFORM else tenant_id
    return f"{who}:{entry.module_code}:{entry.spec.code}:{generation}"


def _db_now(db: Session) -> datetime:
    now: datetime = db.execute(select(func.now())).scalar_one()
    return now


@dataclass(frozen=True)
class _Code:
    code: str


@dataclass(frozen=True)
class JobKey:
    """What the state rows need of a job that may no longer be declared."""

    module_code: str
    spec: _Code


def _context(
    db: Session,
    entry: JobEntry,
    tenant_id: UUID,
    args: dict[str, object],
    attempt: int,
    retention: Retention,
) -> JobRunContext | None:
    """What the handler is given, or ``None``: paused after it was queued."""
    run = JobArgs.model_validate(args)
    state = get_state(db, tenant_id, entry)
    if state is not None and state.paused:
        return None
    return JobRunContext(
        tenant_id=None if tenant_id == PLATFORM else tenant_id,
        module_code=entry.module_code,
        job_code=entry.spec.code,
        generation=run.generation,
        timer_id=run.timer_id,
        idempotency_key=idempotency_key(entry, tenant_id, run.generation),
        attempt=attempt,
        scheduled_for=run.scheduled_for,
        started_at=_db_now(db),
        retention=retention,
    )


def run_once(
    catalogue: JobCatalogue,
    entry: JobEntry,
    tenant_id: UUID,
    given: object,
    context: JobRunContext,
) -> JobOutcome:
    """The handler itself, with nothing recorded."""
    scope = plane_of(tenant_id).scope(tenant_id)
    outcome = catalogue.handler(entry)(given, scope, context)
    if not isinstance(outcome, JobOutcome):
        raise InvalidJobResult("handler must return a JobOutcome")
    return outcome


def call_own_session_job(
    sessions: TaskSessions,
    *,
    catalogue: JobCatalogue,
    entry: JobEntry,
    tenant_id: UUID,
    args: dict[str, object],
    attempt: int,
    retention: Retention = Retention(),
) -> JobOutcome | None:
    """The handler of a job of mode ``own_session``, outside any transaction;
    ``None`` when paused. ``run_job`` then records what this returns."""
    with sessions.transaction() as db:
        context = _context(db, entry, tenant_id, args, attempt, retention)
    if context is None:
        return None
    return run_once(catalogue, entry, tenant_id, sessions, context)


def run_job(
    db: Session,
    *,
    catalogue: JobCatalogue,
    entry: JobEntry,
    tenant_id: UUID,
    args: dict[str, object],
    attempt: int,
    called: tuple[JobOutcome | None] | None = None,
    retention: Retention = Retention(),
) -> None:
    """In the handler's transaction; an exception is the failure. ``called``
    holds what a handler with its own sessions already returned."""
    if called is None:
        context = _context(db, entry, tenant_id, args, attempt, retention)
        outcome = (
            None
            if context is None
            else run_once(catalogue, entry, tenant_id, db, context)
        )
    else:
        (outcome,) = called
    record_run(
        db,
        tenant_id=tenant_id,
        entry=entry,
        now=_db_now(db),
        generation=JobArgs.model_validate(args).generation,
        outcome=OUTCOME_SKIPPED_PAUSED if outcome is None else OUTCOME_OK,
        detail=None if outcome is None else outcome.detail,
    )


def audit_dead_letter(
    db: Session,
    *,
    tenant_id: UUID,
    event_id: UUID,
    module_code: str,
    job_code: str,
    generation: int | None,
    attempts: int,
    error: str,
    now: datetime,
) -> None:
    plane = plane_of(tenant_id)
    plane.audit(
        db,
        tenant_id,
        actor_id="durable_timers.runner",
        action=AUDIT_ACTION_DEAD_LETTER,
        entity_type="job",
        entity_id=f"{module_code}:{job_code}",
        **({} if plane.platform else {"is_success": False, "occurred_at": now}),
        details={
            "event_id": str(event_id),
            "generation": generation,
            "attempts": attempts,
            "error": error,
        },
    )


def record_job_failure(
    db: Session,
    *,
    tenant_id: UUID,
    run_id: UUID,
    outcome: str,
    error: str | None,
) -> None:
    """After a move that ended an attempt of a job run which will be tried
    again, in its own transaction: the next attempt overwrites it anyway.
    ``error`` is ``None`` for an interruption, which is not a failure of the
    job. A run failed for good is recorded by ``settle_job_failure``."""
    plane = plane_of(tenant_id)
    Runs = plane.runs
    if outcome != WAITING or error is None:
        return
    run = db.scalar(
        select(Runs)
        .where(Runs.tenant_id == tenant_id, Runs.id == run_id)
        .execution_options(populate_existing=True)
    )
    if run is None or run.kind != "job":
        return
    record_run(
        db,
        tenant_id=tenant_id,
        entry=JobKey(run.module_code, _Code(run.task_code)),
        now=_db_now(db),
        generation=JobArgs.model_validate(run.args).generation,
        outcome=OUTCOME_FAILED,
        detail=error,
    )


def unsettled_job_runs(db: Session, *, tenant_id: UUID, limit: int = 100) -> list[UUID]:
    plane = plane_of(tenant_id)
    Runs = plane.runs
    return list(
        db.scalars(
            select(Runs.id)
            .where(Runs.tenant_id == tenant_id, Runs.settling)
            # No fixed order: one that cannot be written never stands first.
            .order_by(func.random())
            .limit(limit)
        )
    )


def settle_job_failure(
    db: Session, *, tenant_id: UUID, run_id: UUID
) -> JobDeadLetter | None:
    """Record a job run already failed for good: the job's state, one audit row,
    and no longer settling, all or nothing. It is tried again until it works and
    never runs the handler. Returns what to raise with the health sink once
    committed."""
    plane = plane_of(tenant_id)
    Runs = plane.runs
    run = db.scalar(
        select(Runs)
        .where(
            Runs.tenant_id == tenant_id,
            Runs.id == run_id,
            Runs.settling,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if run is None:
        return None
    entry = JobKey(run.module_code, _Code(run.task_code))
    now = _db_now(db)
    generation = JobArgs.model_validate(run.args).generation
    error = run.last_error_type or "Unknown"
    state = ensure_state(db, tenant_id, entry, now=now)
    # A later generation may have run since: its outcome is the job's state.
    if state.last_generation is None or state.last_generation <= generation:
        record_run(
            db,
            tenant_id=tenant_id,
            entry=entry,
            now=now,
            generation=generation,
            outcome=OUTCOME_FAILED,
            detail=error,
        )
        state.last_outcome = OUTCOME_DEAD_LETTER
        state.dead_letter_event_id = run.id
        state.dead_letter_generation = generation
        state.dead_lettered_at = now
    attempts = run.attempt + run.crash_count
    audit_dead_letter(
        db,
        tenant_id=tenant_id,
        event_id=run.id,
        module_code=run.module_code,
        job_code=run.task_code,
        generation=generation,
        attempts=attempts,
        error=error,
        now=now,
    )
    run.settling = False
    db.flush()
    return JobDeadLetter(
        event_id=run.id,
        tenant_id=None if tenant_id == PLATFORM else tenant_id,
        module_code=run.module_code,
        job_code=run.task_code,
        generation=generation,
        attempts=attempts,
        error=error,
        observed_at=now,
    )


def raise_dead_letter(sink: JobHealthSink, dead_letter: JobDeadLetter) -> None:
    """A failing sink is logged, never raised."""
    try:
        sink.job_dead_lettered(dead_letter)
    except Exception:
        logger.exception(
            "health sink failed for dead-lettered job %s.%s",
            dead_letter.module_code,
            dead_letter.job_code,
        )


__all__ = [
    "AUDIT_ACTION_DEAD_LETTER",
    "InvalidJobResult",
    "audit_dead_letter",
    "call_own_session_job",
    "idempotency_key",
    "raise_dead_letter",
    "record_job_failure",
    "run_job",
    "settle_job_failure",
    "unsettled_job_runs",
]
