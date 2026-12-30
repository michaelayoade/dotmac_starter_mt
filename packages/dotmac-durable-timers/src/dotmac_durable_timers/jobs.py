"""Job catalogue, generation arming and per-tenant job state.

A declared :class:`~dotmac_kernel.jobs.JobSpec` becomes one timer stream per
(tenant, module, job): owner = the declaring module's code, entity kind
``job``, entity id = the job code, purpose ``run``.  The timer ``generation``
is the job generation: it is the idempotency key of one run.

Nothing here reads a clock or commits.  Every instant is passed in; the caller
(the dispatch transport, a staff command, the reconciler) owns the transaction.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Set
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Final, Protocol
from uuid import UUID
from zoneinfo import ZoneInfo

from dotmac_kernel.jobs import (
    JobOutcome,
    JobSpec,
    JobSpecError,
    resolve_job_handler,
    validate_cron,
)
from dotmac_kernel.module_choice import owing_call
from dotmac_kernel.planes import ModulePlane, ModulePlaneSelection
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_durable_timers.cadence import CronSchedule, next_due
from dotmac_durable_timers.limits import Retention
from dotmac_durable_timers.models import JobState, PlatformTimer, Timer
from dotmac_durable_timers.planes import PLATFORM, plane_of
from dotmac_durable_timers.service import (
    SCHEDULED,
    ScheduleResult,
    TimerIdentity,
    TimerOutput,
    TimerSnapshot,
    current_timer,
    hold_timer,
    schedule_timer,
)

if TYPE_CHECKING:
    from dotmac_kernel.modules import ModuleRegistry

logger = logging.getLogger("dotmac_durable_timers.jobs")

JOB_DUE_EVENT: Final[str] = "durable_timers.job_due.v1"
JOB_ENTITY_KIND: Final[str] = "job"
JOB_PURPOSE: Final[str] = "run"

OUTCOME_OK: Final[str] = "ok"
OUTCOME_FAILED: Final[str] = "failed"
OUTCOME_DEAD_LETTER: Final[str] = "dead_letter"
OUTCOME_SKIPPED_PAUSED: Final[str] = "skipped_paused"
_DETAIL_MAX: Final[int] = 500
#: The width of ``job_states.override_cron``.
_CRON_MAX: Final[int] = 120


class JobPlaneUnsupported(RuntimeError):
    """A declared job asks for a plane this application does not install."""


@dataclass(frozen=True, slots=True)
class JobRunContext:
    """The third handler argument. ``idempotency_key`` is stable across every
    retry and redelivery of one generation; use it to dedupe an external effect."""

    tenant_id: UUID | None
    module_code: str
    job_code: str
    generation: int
    timer_id: UUID
    idempotency_key: str
    attempt: int
    scheduled_for: datetime
    started_at: datetime
    #: The runner's settings for the built-in purges.
    retention: Retention = field(default_factory=Retention)


@dataclass(frozen=True, slots=True)
class JobEntry:
    module_code: str
    spec: JobSpec

    @property
    def key(self) -> tuple[str, str]:
        return (self.module_code, self.spec.code)

    @property
    def identity(self) -> TimerIdentity:
        return TimerIdentity(
            owner=self.module_code,
            entity_kind=JOB_ENTITY_KIND,
            entity_id=self.spec.code,
            purpose=JOB_PURPOSE,
        )


class JobCatalogue:
    """The enabled jobs of one assembly, handlers resolved once at build."""

    def __init__(self, entries: Iterable[JobEntry]) -> None:
        by_key: dict[tuple[str, str], JobEntry] = {}
        handlers: dict[tuple[str, str], Callable[..., object]] = {}
        for entry in entries:
            by_key[entry.key] = entry
            handler = resolve_job_handler(entry.spec)
            if entry.spec.even_off:
                handler = owing_call(entry.module_code, handler)
            handlers[entry.key] = handler
        self._entries = by_key
        self._handlers = handlers

    @classmethod
    def from_registry(
        cls,
        registry: ModuleRegistry,
        disabled: Set[str] = frozenset(),
        *,
        module_planes: Iterable[ModulePlaneSelection] | None = None,
    ) -> JobCatalogue:
        """Pass the assembly's ``module_planes`` so a job whose plane the
        assembly does not install for its module is not part of the catalogue."""
        return cls(
            JobEntry(code, spec)
            for code, spec in registry.jobs(disabled, module_planes=module_planes)
        )

    def entries(self) -> tuple[JobEntry, ...]:
        return tuple(self._entries.values())

    def on(self, *, platform: bool) -> tuple[JobEntry, ...]:
        """The platform's jobs, or the organisations'."""
        wanted = ModulePlane.PLATFORM if platform else ModulePlane.TENANT
        return tuple(e for e in self._entries.values() if e.spec.plane == wanted)

    def get(self, module_code: str, job_code: str) -> JobEntry | None:
        return self._entries.get((module_code, job_code))

    def handler(self, entry: JobEntry) -> Callable[..., object]:
        return self._handlers[entry.key]


def tenant_timezone(db: Session, tenant_id: UUID) -> ZoneInfo:
    """The tenant's display timezone (the cron timezone), UTC when unset."""
    from dotmac_kernel.display import load_display

    return load_display(db, tenant_id).timezone


class _Coded(Protocol):
    @property
    def code(self) -> str: ...


class StateKey(Protocol):
    """A job's two codes: all its state row needs."""

    @property
    def module_code(self) -> str: ...

    @property
    def spec(self) -> _Coded: ...


def get_state(
    db: Session, tenant_id: UUID, entry: StateKey, *, again: bool = False
) -> JobState | None:
    """``again`` reads the row anew, also when this session has it already."""
    plane = plane_of(tenant_id)
    States = plane.states
    return db.scalar(
        select(States).where(
            States.tenant_id == tenant_id,
            States.module_code == entry.module_code,
            States.job_code == entry.spec.code,
        ),
        execution_options={"populate_existing": again},
    )


def ensure_state(
    db: Session, tenant_id: UUID, entry: StateKey, *, now: datetime
) -> JobState:
    plane = plane_of(tenant_id)
    States = plane.states
    state = get_state(db, tenant_id, entry)
    if state is None:
        state = States(
            tenant_id=tenant_id,
            module_code=entry.module_code,
            job_code=entry.spec.code,
            paused=False,
            consecutive_failures=0,
            updated_at=now,
        )
        db.add(state)
        db.flush()
    return state


def check_schedule(
    spec: JobSpec, *, interval_seconds: int | None, cron: str | None
) -> None:
    """Refuse a schedule an administrator may not give this job."""
    if (interval_seconds is None) == (cron is None):
        raise JobSpecError("give exactly one of an interval or a cron expression")
    low, high = spec.min_interval_seconds, spec.max_interval_seconds
    if spec.change_hours is not None:
        _within_hours(spec, cron)
    if cron is None:
        gaps = (interval_seconds, interval_seconds)
    else:
        if len(cron) > _CRON_MAX:
            raise JobSpecError(f"a cron expression has at most {_CRON_MAX} characters")
        validate_cron(cron)
        found = CronSchedule(cron).gap_bounds()
        if found is None:
            raise JobSpecError("this expression never or almost never matches")
        gaps = found
    assert gaps[0] is not None and gaps[1] is not None
    if gaps[0] < low or gaps[1] > high:
        raise JobSpecError(
            f"this job must run at least every {high} seconds and no more often "
            f"than every {low} seconds"
        )


def _within_hours(spec: JobSpec, cron: str | None) -> None:
    """A job with hours takes a time of day, never a plain interval."""
    assert spec.change_hours is not None
    first, after = spec.change_hours
    if (first, after) == (0, 24):
        return  # any time, said on purpose
    words = f"this job may only run from {first:02}:00 to {after:02}:00"
    if cron is None:
        raise JobSpecError(f"{words}: give a cron expression")
    validate_cron(cron)
    if not set(CronSchedule(cron).hours) <= set(range(first, after)):
        raise JobSpecError(words)


def outside_hours(db: Session, tenant_id: UUID, spec: JobSpec, now: datetime) -> str:
    """The job's hours in words when ``now`` is outside them; else empty."""
    if spec.change_hours is None:
        return ""
    first, after = spec.change_hours
    platform = tenant_id == PLATFORM
    zone = ZoneInfo("UTC") if platform else tenant_timezone(db, tenant_id)
    if first <= now.astimezone(zone).hour < after:
        return ""
    return f"{first:02}:00 to {after:02}:00"


def scheduled_spec(spec: JobSpec, state: JobState | None) -> JobSpec:
    """The declared job with the administrator's schedule on top, if any. One
    that the declaration no longer allows is ignored."""
    if state is None or not spec.pausable:
        return spec
    interval, cron = state.override_interval_seconds, state.override_cron
    if interval is None and cron is None:
        return spec
    try:
        check_schedule(spec, interval_seconds=interval, cron=cron)
    except JobSpecError as exc:
        logger.warning("stored schedule of job %s ignored: %s", spec.code, exc)
        return spec
    return replace(spec, interval_seconds=interval, cron=cron)


def arm(
    db: Session,
    *,
    tenant_id: UUID,
    entry: JobEntry,
    now: datetime,
    after: datetime | None = None,
    due_at: datetime | None = None,
    retention: Retention = Retention(),
) -> ScheduleResult:
    """Schedule the next generation (superseding any live one) in ``db``'s
    transaction. ``due_at`` forces the instant (run-now); otherwise cadence
    counts from ``after`` (default ``now``) in the tenant timezone."""
    scope = plane_of(tenant_id).scope(tenant_id)
    # Held first: a schedule changed until now counts, a later change waits and
    # then finds this generation.
    hold_timer(db, scope=scope, identity=entry.identity)
    state = get_state(db, tenant_id, entry, again=True)
    if due_at is None:
        spec = scheduled_spec(entry.spec, state)
        # Only a cron cadence reads the tenant timezone setting.
        tz = (
            tenant_timezone(db, tenant_id)
            if spec.cron and tenant_id != PLATFORM
            else ZoneInfo("UTC")
        )
        due_at = next_due(spec, after=after or now, tz=tz)
    return schedule_timer(
        db,
        scope=scope,
        identity=entry.identity,
        due_at=due_at,
        output=TimerOutput(JOB_DUE_EVENT),
        recorded_at=now,
        expires_at=now + timedelta(seconds=retention.timer_history_seconds),
        after_generation=None if state is None else state.last_generation,
    )


def _outbox_status(db: Session, tenant_id: UUID, snapshot: TimerSnapshot) -> str | None:
    plane = plane_of(tenant_id)
    Timers = PlatformTimer if plane.platform else Timer
    event_id = db.scalar(
        select(Timers.outbox_event_id).where(Timers.id == snapshot.timer_id)
    )
    if event_id is None:
        return None
    return db.scalar(select(plane.events.status).where(plane.events.id == event_id))


def needs_arming(db: Session, tenant_id: UUID, entry: JobEntry) -> bool:
    """True when an unpaused job has no live, deliverable generation.

    Covers a first run, a stream whose last generation was terminal, a
    generation whose outbox row was settled without running it (a paused fire)
    one whose outbox row was dead-lettered, and one whose outbox row no longer
    exists (purged).
    """
    snapshot = current_timer(
        db, scope=plane_of(tenant_id).scope(tenant_id), identity=entry.identity
    )
    if snapshot is None or snapshot.status != SCHEDULED:
        return True
    # `None`: the outbox row is gone (purged after a long pause); the generation
    # can never be delivered, so it needs arming like a settled or dead one.
    return _outbox_status(db, tenant_id, snapshot) in {None, "sent", "dead"}


def jobs_to_arm(
    db: Session, *, tenant_id: UUID, catalogue: JobCatalogue
) -> list[JobEntry]:
    """Every unpaused declared job without a live generation: what
    ``needs_arming`` says of one job, asked for all in the same two queries,
    however many jobs there are."""
    entries = catalogue.on(platform=tenant_id == PLATFORM)
    plane = plane_of(tenant_id)
    States = plane.states
    Timers = PlatformTimer if plane.platform else Timer
    paused = select(States.module_code, States.job_code).where(
        States.tenant_id == tenant_id, States.paused.is_(True)
    )
    live = (
        select(Timers.owner, Timers.entity_id)
        .join(plane.events, plane.events.id == Timers.outbox_event_id)
        .where(
            Timers.owner.in_({entry.module_code for entry in entries}),
            Timers.entity_kind == JOB_ENTITY_KIND,
            Timers.purpose == JOB_PURPOSE,
            Timers.status == SCHEDULED,
            plane.events.status.not_in(("sent", "dead")),
        )
    )
    if not plane.platform:
        live = live.where(Timer.tenant_id == tenant_id)
    settled = {tuple(row) for query in (paused, live) for row in db.execute(query)}
    return [entry for entry in entries if entry.key not in settled]


def arm_if_needed(
    db: Session,
    *,
    tenant_id: UUID,
    entry: JobEntry,
    now: datetime,
    retention: Retention = Retention(),
) -> bool:
    """Arm one job found by ``jobs_to_arm``, unless that has changed. Idempotent;
    safe to run from several runners (the identity lock serialises, the partial
    unique index forbids two live generations)."""
    # Look again with the stream held: a "run now" pressed since the first look
    # must not be replaced by the usual time, and a pause counts.
    scope = plane_of(tenant_id).scope(tenant_id)
    hold_timer(db, scope=scope, identity=entry.identity)
    state = get_state(db, tenant_id, entry, again=True)
    if state is not None and state.paused:
        return False
    if not needs_arming(db, tenant_id, entry):
        return False
    arm(db, tenant_id=tenant_id, entry=entry, now=now, retention=retention)
    return True


def _detail(value: str | None) -> str | None:
    return None if value is None else value[:_DETAIL_MAX]


def record_run(
    db: Session,
    *,
    tenant_id: UUID,
    entry: StateKey,
    now: datetime,
    generation: int,
    outcome: str,
    detail: str | None,
) -> JobState:
    state = ensure_state(db, tenant_id, entry, now=now)
    state.last_run_at = now
    state.last_generation = generation
    state.last_outcome = outcome
    state.last_detail = _detail(detail)
    state.updated_at = now
    if outcome == OUTCOME_OK:
        state.consecutive_failures = 0
        state.exhausted_event_id = None
        state.dead_letter_event_id = None
        state.dead_letter_generation = None
        state.dead_lettered_at = None
    elif outcome == OUTCOME_FAILED:
        state.consecutive_failures += 1
    db.flush()
    return state


__all__ = [
    "JOB_DUE_EVENT",
    "JOB_ENTITY_KIND",
    "JOB_PURPOSE",
    "OUTCOME_DEAD_LETTER",
    "OUTCOME_FAILED",
    "OUTCOME_OK",
    "OUTCOME_SKIPPED_PAUSED",
    "JobCatalogue",
    "JobEntry",
    "JobOutcome",
    "JobPlaneUnsupported",
    "JobRunContext",
    "JobState",
    "arm",
    "arm_if_needed",
    "ensure_state",
    "get_state",
    "jobs_to_arm",
    "needs_arming",
    "record_run",
    "tenant_timezone",
]
