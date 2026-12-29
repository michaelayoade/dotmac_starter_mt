"""Staff reads and governed commands over declared jobs (service layer).

Routers and web pages call these; they validate, mutate and flush, never
commit, and never write the audit row themselves (the adapter does, with the
authenticated actor, so every command is attributable).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from dotmac_kernel.exceptions import BadRequestError, ConflictError, NotFoundError
from dotmac_kernel.jobs import JobSpec, JobSpecError
from dotmac_kernel.planes import ModulePlane
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from dotmac_durable_timers.jobs import (
    JobCatalogue,
    JobEntry,
    arm,
    check_schedule,
    needs_arming,
    outside_hours,
    scheduled_spec,
)
from dotmac_durable_timers.models import JobState
from dotmac_durable_timers.planes import PLATFORM, plane_of
from dotmac_durable_timers.service import (
    SCHEDULED,
    ScheduleResult,
    current_timer,
    hold_timer,
)


@dataclass(frozen=True, slots=True)
class JobView:
    """Detached, template-safe view of one job for one tenant."""

    module_code: str
    job_code: str
    description: str
    cadence: str
    paused: bool
    paused_at: datetime | None
    paused_by: str | None
    generation: int | None
    next_due_at: datetime | None
    last_run_at: datetime | None
    last_outcome: str | None
    last_detail: str | None
    consecutive_failures: int
    dead_lettered_at: datetime | None
    dead_letter_generation: int | None
    default_cadence: str = ""
    schedule_changed: bool = False
    schedule_fixed: bool = False
    always_on: bool = False
    #: How long the last finished run took.
    last_seconds: float | None = None
    #: The job's hours, when it is outside them now.
    outside_hours: str = ""

    @property
    def key(self) -> str:
        return f"{self.module_code}:{self.job_code}"


def _cadence(spec: JobSpec) -> str:
    if spec.interval_seconds is not None:
        return f"every {spec.interval_seconds}s"
    return f"cron {spec.cron}"


def list_jobs(
    db: Session, *, tenant_id: UUID, catalogue: JobCatalogue
) -> list[JobView]:
    plane = plane_of(tenant_id)
    now = db.execute(select(func.now())).scalar_one()
    States = plane.states
    states = {
        (s.module_code, s.job_code): s
        for s in db.scalars(select(States).where(States.tenant_id == tenant_id))
    }
    Runs = plane.runs
    took = {
        (module_code, job_code): (finished - started).total_seconds()
        for module_code, job_code, started, finished in db.execute(
            select(Runs.module_code, Runs.task_code, Runs.started_at, Runs.finished_at)
            .where(
                Runs.tenant_id == tenant_id,
                Runs.kind == "job",
                Runs.started_at.is_not(None),
                Runs.finished_at.is_not(None),
            )
            .order_by(Runs.module_code, Runs.task_code, Runs.finished_at.desc())
            .distinct(Runs.module_code, Runs.task_code)
        )
    }
    views: list[JobView] = []
    for entry in catalogue.on(platform=tenant_id == PLATFORM):
        state = states.get(entry.key)
        snapshot = current_timer(
            db, scope=plane_of(tenant_id).scope(tenant_id), identity=entry.identity
        )
        live = snapshot is not None and snapshot.status == SCHEDULED
        spec = scheduled_spec(entry.spec, state)
        views.append(
            JobView(
                module_code=entry.module_code,
                job_code=entry.spec.code,
                description=entry.spec.description,
                cadence=_cadence(spec),
                default_cadence=_cadence(entry.spec),
                schedule_changed=spec is not entry.spec,
                schedule_fixed=not entry.spec.pausable,
                always_on=not entry.spec.switchable,
                paused=bool(state and state.paused),
                paused_at=state.paused_at if state else None,
                paused_by=state.paused_by if state else None,
                generation=snapshot.generation if snapshot else None,
                next_due_at=snapshot.due_at if live and snapshot else None,
                last_run_at=state.last_run_at if state else None,
                last_outcome=state.last_outcome if state else None,
                last_detail=state.last_detail if state else None,
                consecutive_failures=state.consecutive_failures if state else 0,
                dead_lettered_at=state.dead_lettered_at if state else None,
                dead_letter_generation=state.dead_letter_generation if state else None,
                last_seconds=took.get((entry.module_code, entry.spec.code)),
                outside_hours=outside_hours(db, tenant_id, entry.spec, now),
            )
        )
    return views


def dead_letters(views: list[JobView]) -> list[JobView]:
    return [v for v in views if v.dead_lettered_at is not None]


def _own_plane(tenant_id: UUID, entry: JobEntry) -> None:
    """An organisation's screen never changes a platform job, nor the reverse."""
    if (entry.spec.plane == ModulePlane.PLATFORM) != (tenant_id == PLATFORM):
        raise NotFoundError("no such job")


def run_now(
    db: Session,
    *,
    tenant_id: UUID,
    entry: JobEntry,
    now: datetime,
    reason: str = "",
) -> ScheduleResult:
    """Make the job due immediately as its next generation (the live one is
    superseded; cadence resumes from the run's completion)."""
    _own_plane(tenant_id, entry)
    hours = outside_hours(db, tenant_id, entry.spec, now)
    if hours and not reason.strip():
        raise BadRequestError(f"This job runs from {hours}. Say why it runs now.")
    state = _locked_state(db, tenant_id, entry, now=now)
    if state.paused:
        raise ConflictError("job is paused; resume it before running it now")
    return arm(db, tenant_id=tenant_id, entry=entry, now=now, due_at=now)


def pause(
    db: Session, *, tenant_id: UUID, entry: JobEntry, now: datetime, actor: str
) -> bool:
    """Pause scheduling. Returns False when it already was (no change)."""
    _own_plane(tenant_id, entry)
    if not entry.spec.switchable:
        raise ConflictError("this job may not be switched off")
    state = _locked_state(db, tenant_id, entry, now=now)
    if state.paused:
        return False
    state.paused = True
    state.paused_at = now
    state.paused_by = actor[:255]
    state.updated_at = now
    db.flush()
    return True


def resume(db: Session, *, tenant_id: UUID, entry: JobEntry, now: datetime) -> bool:
    """Resume scheduling and re-arm if no deliverable generation is live."""
    _own_plane(tenant_id, entry)
    # Held, so that a schedule change made at the same time is seen.
    state = _locked_state(db, tenant_id, entry, now=now)
    if not state.paused:
        return False
    state.paused = False
    state.paused_at = None
    state.paused_by = None
    state.updated_at = now
    db.flush()
    if needs_arming(db, tenant_id, entry):
        arm(db, tenant_id=tenant_id, entry=entry, now=now)
    return True


def _schedulable(entry: JobEntry) -> None:
    if not entry.spec.pausable:
        raise ConflictError("this job's schedule is fixed")


def _locked_state(
    db: Session, tenant_id: UUID, entry: JobEntry, *, now: datetime
) -> JobState:
    """The job's state row, created if need be, held until the change commits,
    so that two changes at once happen one after the other."""
    plane = plane_of(tenant_id)
    States = plane.states
    db.execute(
        insert(States)
        .values(
            # A platform row has no organisation column to write.
            **({} if plane.platform else {"tenant_id": tenant_id}),
            module_code=entry.module_code,
            job_code=entry.spec.code,
            paused=False,
            consecutive_failures=0,
            updated_at=now,
        )
        .on_conflict_do_nothing()
    )
    return db.execute(
        select(States)
        .where(
            States.tenant_id == tenant_id,
            States.module_code == entry.module_code,
            States.job_code == entry.spec.code,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one()


def _is_due(db: Session, tenant_id: UUID, entry: JobEntry, *, now: datetime) -> bool:
    """Whether the planned run only waits to be picked up; held until commit."""
    scope = plane_of(tenant_id).scope(tenant_id)
    hold_timer(db, scope=scope, identity=entry.identity)
    if needs_arming(db, tenant_id, entry):
        return False
    planned = current_timer(db, scope=scope, identity=entry.identity)
    # ``now`` was read before this change waited for the stream: a run asked for
    # meanwhile lies after it and is due all the same.
    held_at: datetime = db.execute(select(func.clock_timestamp())).scalar_one()
    return planned is not None and planned.due_at <= max(now, held_at)


def _apply_schedule(
    db: Session,
    *,
    tenant_id: UUID,
    entry: JobEntry,
    now: datetime,
    interval_seconds: int | None,
    cron: str | None,
    seen: str | None,
) -> tuple[str, str]:
    """Store the override and count the next run from now. Returns the schedule
    before and after. ``seen`` is the schedule the person was looking at."""
    state = _locked_state(db, tenant_id, entry, now=now)
    before = _cadence(scheduled_spec(entry.spec, state))
    if seen is not None and seen != before:
        raise ConflictError(
            f"the schedule was changed meanwhile, to {before}: reload and try again"
        )
    stored = (state.override_interval_seconds, state.override_cron)
    state.override_interval_seconds = interval_seconds
    state.override_cron = cron
    state.updated_at = now
    db.flush()
    after = _cadence(scheduled_spec(entry.spec, state))
    if stored != (interval_seconds, cron):
        # A run that is already due stays, "run now" included; the one after it
        # is planned by the new schedule. A paused job plans nothing new, but
        # what it has planned must not come at the old time once it is resumed.
        due = _is_due(db, tenant_id, entry, now=now)
        if not due and not (state.paused and needs_arming(db, tenant_id, entry)):
            arm(db, tenant_id=tenant_id, entry=entry, now=now)
    return before, after


def set_schedule(
    db: Session,
    *,
    tenant_id: UUID,
    entry: JobEntry,
    now: datetime,
    interval_seconds: int | None = None,
    cron: str | None = None,
    seen: str | None = None,
) -> tuple[str, str]:
    """Put an administrator's schedule over the declared one."""
    _own_plane(tenant_id, entry)
    _schedulable(entry)
    cron = None if cron is None else " ".join(cron.split())
    try:
        check_schedule(entry.spec, interval_seconds=interval_seconds, cron=cron)
    except JobSpecError as exc:
        raise BadRequestError(str(exc)) from None
    return _apply_schedule(
        db,
        tenant_id=tenant_id,
        entry=entry,
        now=now,
        interval_seconds=interval_seconds,
        cron=cron,
        seen=seen,
    )


def reset_schedule(
    db: Session,
    *,
    tenant_id: UUID,
    entry: JobEntry,
    now: datetime,
    seen: str | None = None,
) -> tuple[str, str]:
    """Go back to the declared schedule."""
    _own_plane(tenant_id, entry)
    _schedulable(entry)
    return _apply_schedule(
        db,
        tenant_id=tenant_id,
        entry=entry,
        now=now,
        interval_seconds=None,
        cron=None,
        seen=seen,
    )


__all__ = [
    "JobView",
    "dead_letters",
    "list_jobs",
    "pause",
    "reset_schedule",
    "resume",
    "run_now",
    "set_schedule",
]
