"""The moves of a task run: start, finish, fail, lose, renew, recover.

Every change of a run's status, apart from ``enqueue_task`` and ``cancel_run``,
is one function here. Each takes the caller's tenant session, locks the run or
guards its ``UPDATE`` on the run token, and never commits.

A run that is ``running`` belongs to whoever holds its token. The holder renews
a short lease; an expired lease is recovered as a crash. A move made with an old
token changes nothing. All times are read from and compared by the database.

The wake-up event only wakes a runner. ``start_run`` says what to do with it,
and ``close_wake_up``/``push_wake_up`` do that on the dispatcher's session.
"""

from __future__ import annotations

import json
import logging
import random
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Final, Literal
from uuid import UUID, uuid4

from dotmac_kernel.app_keys import outside_paused
from dotmac_kernel.delivery import DEFERRED_OUTSIDE_PAUSED
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.jobs import JobSpec, TaskSpec
from dotmac_kernel.outbox_event_types import active_outbox_event_types
from dotmac_kernel.transactions import conflict_savepoint
from pydantic import BaseModel, ValidationError
from sqlalchemy import (
    Select,
    and_,
    case,
    exists,
    func,
    or_,
    select,
    text,
    tuple_,
    update,
)
from sqlalchemy.exc import DBAPIError, IntegrityError, OperationalError
from sqlalchemy.orm import Session, aliased
from sqlalchemy.sql.elements import ColumnElement

from dotmac_durable_timers.models import TaskRun
from dotmac_durable_timers.organisations import Organisations
from dotmac_durable_timers.planes import PLATFORM, plane_of
from dotmac_durable_timers.tasks import (
    CANCELLED,
    DEFAULT_MAX_ARGS_BYTES,
    EXPIRED,
    FAILED,
    OUTCOME_UNKNOWN,
    QUEUED,
    REFUSED,
    RUNNING,
    SUCCEEDED,
    TASK_EVENT_FAMILY,
    WAITING,
    TaskError,
    add_wake_up,
    queue_failure_signal,
)

if TYPE_CHECKING:
    from dotmac_kernel.messaging.models import OutboxEvent

logger = logging.getLogger("dotmac_durable_timers.execution")

#: Reads the kernel's table through the caller's session.
_ORGANISATION_TABLE: Final = Organisations(None)  # type: ignore[arg-type]

#: What a move returns when the token no longer holds the run.
STALE: Final[str] = "stale"

UNKNOWN_TASK: Final[str] = "UnknownTask"
ARGUMENTS_NOT_ACCEPTED: Final[str] = "ArgumentsNotAccepted"
CRASH_LIMIT: Final[str] = "CrashLimit"
#: A run that asked for later too often or too far ahead.
RETRY_AT: Final[str] = "RetryAt"
RETRY_AT_TOO_FAR: Final[str] = "RetryAtTooFar"

_RUNNING_KEY_INDEX: Final[str] = "uq_task_runs_running_concurrency"
_TRANSIENT_STATES: Final[frozenset[str]] = frozenset(
    {"40001", "40P01", "55P03", "57P01"}
)
_ERROR_TYPE_MAX: Final[int] = 120
_PROGRESS_LOCK_WAIT: Final[str] = "100ms"
_JOB_HARD_SECONDS: Final[int] = 300
_JOB_SOFT_MARGIN: Final[int] = 60


class JobArgs(BaseModel):
    """What the run of a scheduled job carries."""

    generation: int
    timer_id: UUID
    scheduled_for: datetime


@dataclass(frozen=True)
class _ListBackoff:
    seconds: tuple[int, ...]

    def delay_seconds(self, failed_attempts: int) -> int:
        return self.seconds[min(max(failed_attempts, 1), len(self.seconds)) - 1]


@dataclass(frozen=True)
class JobRunSpec:
    """A declared job read with the same names as a task. A job must be
    idempotent, so it is safe to repeat and every error is retried."""

    max_attempts: int
    backoff: _ListBackoff
    soft_limit_seconds: int
    hard_limit_seconds: int
    safe_to_repeat: bool = True
    retry_on: tuple[type[Exception], ...] = (Exception,)
    args_model: type[BaseModel] = JobArgs
    mode: str = "transaction"
    platform: bool = False
    snapshot: bool = False

    @classmethod
    def of(cls, spec: JobSpec) -> JobRunSpec:
        hard = spec.hard_limit_seconds or _JOB_HARD_SECONDS
        return cls(
            max_attempts=spec.max_attempts,
            backoff=_ListBackoff(tuple(spec.backoff_seconds)),
            soft_limit_seconds=max(hard - _JOB_SOFT_MARGIN, hard * 4 // 5),
            hard_limit_seconds=hard,
            mode=spec.mode,
            platform=spec.plane == "platform",
            snapshot=spec.snapshot,
        )


_job_specs: dict[tuple[str, str], JobRunSpec] = {}


def install_job_specs(specs: Mapping[tuple[str, str], JobSpec]) -> None:
    """The jobs this process may run, by (module code, job code)."""
    _job_specs.clear()
    _job_specs.update({key: JobRunSpec.of(spec) for key, spec in specs.items()})


@dataclass(frozen=True)
class RunPolicy:
    """Settings of the moves. The defaults apply until a setting replaces them."""

    lease_seconds: int = 90
    crash_limit: int = 3
    #: How long a task this runner does not know, or arguments it does not
    #: accept, wait for a runner that does.
    refuse_after_seconds: int = 86_400
    locked_retry_seconds: int = 5
    #: A run waiting for a busy key asks again after this long for itself and
    #: for each run waiting ahead of it, up to the maximum. A release wakes the
    #: next run at once, so the long wait only saves asking.
    busy_retry_seconds: int = 30
    busy_retry_max_seconds: int = 600
    unready_retry_seconds: int = 60
    #: How often, and how far ahead, a handler may ask to be run later.
    max_postponements: int = 20
    max_postpone_seconds: int = 30 * 86_400
    #: "Again now" waits at least this long.
    min_postpone_seconds: int = 30
    #: A task run still not accepted after this long ends ``refused``. Others of
    #: its key pass it meanwhile. ``refuse_after_seconds`` governs jobs and lost
    #: leases.
    refused_after_seconds: int = 900
    suspended_retry_seconds: int = 300
    #: The random part added to a wait, as a share of it.
    jitter: float = 0.2
    #: Lanes served here and their priority; a lane left out ranks 0 and nothing
    #: yields to it.
    lane_priority: Mapping[str, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        whole = (
            self.lease_seconds,
            self.crash_limit,
            self.refuse_after_seconds,
            self.locked_retry_seconds,
            self.busy_retry_seconds,
            self.busy_retry_max_seconds,
            self.unready_retry_seconds,
            self.max_postponements,
            self.max_postpone_seconds,
            self.min_postpone_seconds,
            self.refused_after_seconds,
            self.suspended_retry_seconds,
        )
        if not all(isinstance(v, int) and v > 0 for v in whole) or self.jitter < 0:
            raise TaskError("run policy values must be positive")


@dataclass(frozen=True)
class Started:
    """The run is now the caller's. Commit, then close the wake-up."""

    run_id: UUID
    token: UUID
    task: str
    spec: TaskSpec | JobRunSpec
    args: dict[str, object]
    attempt: int
    kind: str = "task"
    lane: str = "default"


@dataclass(frozen=True)
class CloseWakeUp:
    """This event has nothing left to do."""


@dataclass(frozen=True)
class PushBack:
    """Deliver this event again at ``until``; the run is unchanged."""

    until: datetime
    reason: str


@dataclass(frozen=True)
class Renewal:
    """By run token. ``held`` includes rows that were locked and so not renewed
    this time."""

    renewed: frozenset[UUID]
    held: frozenset[UUID]
    stop: frozenset[UUID]
    lost: frozenset[UUID]


def _now(db: Session) -> datetime:
    now: datetime = db.execute(select(func.clock_timestamp())).scalar_one()
    return now


def _require_tenant(db: Session, tenant_id: UUID) -> None:
    """Every move refuses a session bound to another organisation, or to none:
    row security would otherwise show it no run, which reads as "nothing to do"."""
    wanted = None if tenant_id == PLATFORM else tenant_id
    if db.execute(select(func.app_current_tenant_id())).scalar_one() != wanted:
        raise TaskError("the session is not bound to the run's organisation")


def _after(seconds: float) -> ColumnElement[datetime]:
    return func.clock_timestamp() + func.make_interval(0, 0, 0, 0, 0, 0, seconds)


def _jittered(seconds: float, policy: RunPolicy) -> timedelta:
    return timedelta(seconds=seconds * (1 + random.random() * policy.jitter))  # noqa: S311


def _spec(run: TaskRun) -> TaskSpec | JobRunSpec | None:
    if run.kind == "job":
        found = _job_specs.get((run.module_code, run.task_code))
        # A run never starts a job of the other plane.
        if found is None or found.platform != (run.tenant_id == PLATFORM):
            return None
        return found
    return active_outbox_event_types().task(run.module_code, run.task_code)


def _busy_seconds(db: Session, run: TaskRun, policy: RunPolicy) -> int:
    """Longer the further back in its key's queue the run stands."""
    plane = plane_of(run.tenant_id)
    Runs = plane.runs
    most = max(policy.busy_retry_max_seconds // policy.busy_retry_seconds, 1)
    ahead = (
        select(Runs.id)
        .where(
            Runs.tenant_id == run.tenant_id,
            Runs.concurrency_key == run.concurrency_key,
            Runs.status.in_((QUEUED, WAITING)),
            Runs.due_at < run.due_at,
        )
        .limit(most)
    )
    count = db.execute(select(func.count()).select_from(ahead.subquery())).scalar_one()
    return min(policy.busy_retry_seconds * (1 + count), policy.busy_retry_max_seconds)


def _park(
    db: Session,
    tenant_id: UUID,
    seconds: int,
    *,
    key: str | None = None,
) -> None:
    """Take every waiting wake-up that could not start anyway, of one key or of
    the whole organisation, out of the claim's way at once. A release wakes the
    next run of a key; ``seconds`` is the longest a parked run can be late."""
    plane = plane_of(tenant_id)
    Runs = plane.runs
    Events = plane.events
    query = update(Events).where(
        plane.of_events(tenant_id),
        Events.status == "pending",
        Events.available_at <= func.now(),
        Events.event_type.startswith(TASK_EVENT_FAMILY, autoescape=True),
    )
    if key is not None:
        query = query.where(
            Events.id.in_(
                select(Runs.wake_event_id).where(
                    Runs.tenant_id == tenant_id,
                    Runs.concurrency_key == key,
                    Runs.status.in_((QUEUED, WAITING)),
                )
            )
        )
    db.execute(
        query.values(available_at=_after(seconds)).execution_options(
            synchronize_session=False
        )
    )


def yield_turn(db: Session, *, tenant_id: UUID, keep: int = 50) -> None:
    """After a start: this organisation's oldest waiting wake-ups go to the back
    of the queue, in their order, so that another organisation's come first."""
    plane = plane_of(tenant_id)
    Events = plane.events
    _require_tenant(db, tenant_id)
    oldest = (
        select(Events.id)
        .where(
            plane.of_events(tenant_id),
            Events.status == "pending",
            Events.available_at <= func.now(),
            Events.event_type.startswith(TASK_EVENT_FAMILY, autoescape=True),
        )
        .order_by(Events.available_at)
        .limit(keep)
    )
    # A wake-up another runner holds keeps its place: waiting for it could
    # deadlock with that runner's start.
    held = db.scalars(oldest.with_for_update(skip_locked=True)).all()
    db.execute(
        update(Events)
        .where(plane.of_events(tenant_id), Events.id.in_(held))
        .values(
            available_at=func.now() - (func.now() - Events.available_at) / 1_000_000
        )
        .execution_options(synchronize_session=False)
    )


def expired_runs(db: Session, *, tenant_id: UUID, limit: int = 1000) -> list[UUID]:
    """The runs whose lease has ended, in no fixed order, so that one that
    cannot be recovered does not always stand first."""
    plane = plane_of(tenant_id)
    Runs = plane.runs
    _require_tenant(db, tenant_id)
    return list(
        db.scalars(
            select(Runs.id)
            .where(
                Runs.tenant_id == tenant_id,
                Runs.status == RUNNING,
                Runs.lease_until < func.clock_timestamp(),
            )
            .order_by(func.random())
            .limit(limit)
        )
    )


def _outranking(
    db: Session, run: TaskRun, priorities: Mapping[str, int]
) -> TaskRun | None:
    """A due run of a higher lane waiting on the same key that could start."""
    plane = plane_of(run.tenant_id)
    Runs = plane.runs
    Events = plane.events
    if run.holds_key:
        return None
    mine = priorities.get(run.lane, 0)
    higher = [lane for lane, value in priorities.items() if value > mine]
    if run.concurrency_key is None or not higher:
        return None
    for other in db.scalars(
        select(Runs)
        .join(
            Events,
            plane.wakes(),
        )
        .where(
            # Its wake-up was lost: it must not hold the key for good.
            Events.status.in_(("pending", "claimed")),
            Runs.tenant_id == run.tenant_id,
            Runs.concurrency_key == run.concurrency_key,
            Runs.id != run.id,
            Runs.holds_key.is_(False),
            Runs.lane.in_(higher),
            Runs.status.in_((QUEUED, WAITING)),
            Runs.due_at <= func.clock_timestamp(),
            (Runs.expires_at.is_(None)) | (Runs.expires_at > func.clock_timestamp()),
        )
        .limit(10)
    ):
        spec = _spec(other)
        if spec is None:
            continue
        try:
            spec.args_model.model_validate(other.args)
        except ValidationError:
            continue
        return other
    return None


def _end(
    db: Session,
    run: TaskRun,
    status: str,
    error_type: str | None,
    policy: RunPolicy,
) -> str:
    run.status = status
    run.run_token = None
    run.lease_until = None
    run.wake_event_id = None
    run.finished_at = _now(db)
    if error_type is not None:
        run.last_error_type = error_type[:_ERROR_TYPE_MAX]
    # Decided here, recorded afterwards: see ``job_runs.settle_job_failure``. A
    # record that cannot be written must not leave the handler to run again.
    if status == FAILED and run.kind == "job":
        run.settling = True
    db.flush()
    queue_failure_signal(db, run)
    wake_next_for_key(
        db,
        tenant_id=run.tenant_id,
        concurrency_key=run.concurrency_key,
        priorities=policy.lane_priority,
    )
    return status


def _wait(db: Session, run: TaskRun, delay: timedelta, policy: RunPolicy) -> str:
    due_at = _now(db) + delay
    run.status = WAITING
    run.run_token = None
    run.lease_until = None
    run.due_at = due_at
    add_wake_up(db, run, due_at)
    wake_next_for_key(
        db,
        tenant_id=run.tenant_id,
        concurrency_key=run.concurrency_key,
        priorities=policy.lane_priority,
    )
    return WAITING


def _held(db: Session, tenant_id: UUID, run_id: UUID, token: UUID) -> TaskRun | None:
    """The run under lock, if ``token`` still holds it. Read under the lock: a
    child may have committed just before it died."""
    plane = plane_of(tenant_id)
    Runs = plane.runs
    return db.scalar(
        select(Runs)
        .where(
            Runs.tenant_id == tenant_id,
            Runs.id == run_id,
            Runs.status == RUNNING,
            Runs.run_token == token,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def _older_of_lane(run: TaskRun) -> Select[tuple[TaskRun, OutboxEvent]]:
    """The longest-due run of this lane, due before ``run``, that is free to
    start, with its wake-up. The caller locks both: a wake-up another runner
    could claim meanwhile would be closed under the run it moves to."""
    plane = plane_of(run.tenant_id)
    Runs = plane.runs
    Events = plane.events
    holder = aliased(Runs)
    return (
        select(Runs, Events)
        .join(
            Events,
            plane.wakes(),
        )
        .where(
            Runs.tenant_id == run.tenant_id,
            Runs.lane == run.lane,
            Runs.status.in_((QUEUED, WAITING)),
            Runs.due_at < run.due_at,
            Runs.refused_since.is_(None),
            Runs.holds_key.is_(False),
            ~exists().where(
                holder.tenant_id == run.tenant_id,
                holder.concurrency_key == Runs.concurrency_key,
                holder.status == RUNNING,
            ),
            Events.status == "pending",
            Events.available_at <= func.now(),
        )
        .order_by(Runs.due_at, Runs.queued_at, Runs.id)
        .limit(1)
    )


def _change_places(
    db: Session, run: TaskRun, older: TaskRun, theirs: OutboxEvent, event_id: UUID
) -> TaskRun:
    """``older`` takes the turn of ``run``: the two wake-ups change places.
    Organisations taking turns move wake-ups back, and without this new ones
    would overtake old ones for good."""
    plane = plane_of(run.tenant_id)
    Events = plane.events
    mine = db.get(Events, event_id)
    if mine is None:
        return run
    mine.payload, theirs.payload = dict(theirs.payload), dict(mine.payload)
    run.wake_event_id, older.wake_event_id = older.wake_event_id, event_id
    db.flush()
    return older


def _held_behind(db: Session, run: TaskRun) -> bool:
    """Whether an earlier run of a key that keeps its order still has to start."""
    plane = plane_of(run.tenant_id)
    Runs = plane.runs
    Events = plane.events
    query = (
        select(Runs.id)
        .join(
            Events,
            plane.wakes(),
        )
        .where(
            Runs.tenant_id == run.tenant_id,
            Runs.concurrency_key == run.concurrency_key,
            Runs.id != run.id,
            tuple_(Runs.queued_at, Runs.id) < (run.queued_at, run.id),
            or_(
                Runs.status == WAITING,
                and_(
                    Runs.status == QUEUED,
                    Runs.due_at <= func.clock_timestamp(),
                    or_(
                        Runs.expires_at.is_(None),
                        Runs.expires_at > func.clock_timestamp(),
                    ),
                ),
            ),
            # A run whose wake-up was lost holds nothing back.
            Events.status.in_(("pending", "claimed")),
        )
        .limit(1)
    )
    if not run.holds_key:
        query = query.where(Runs.holds_key)
    return db.scalar(query) is not None


def start_run(
    db: Session,
    *,
    tenant_id: UUID,
    run_id: UUID,
    event_id: UUID,
    runner: str,
    event_lane: str | None = None,
    oldest_first: bool = False,
    is_active: Callable[[Session, UUID], bool] | None = None,
    policy: RunPolicy = RunPolicy(),
) -> Started | CloseWakeUp | PushBack:
    """Take the run named by a claimed wake-up, or say what to do with the
    event. Only the event the run is waiting for can start it, or for a queued
    run the wake-up of a higher lane that a later request added: ``event_lane``,
    the lane the event was claimed from, then becomes the run's lane."""
    plane = plane_of(tenant_id)
    Runs = plane.runs
    _require_tenant(db, tenant_id)
    query = select(Runs).where(Runs.tenant_id == tenant_id, Runs.id == run_id)
    run = db.scalar(
        query.with_for_update(skip_locked=True).execution_options(
            populate_existing=True
        )
    )

    def push(seconds: float, reason: str) -> PushBack:
        return PushBack(_now(db) + _jittered(seconds, policy), reason)

    if run is None:
        if db.scalar(query.with_only_columns(Runs.id)) is None:
            return CloseWakeUp()
        return push(policy.locked_retry_seconds, "locked")
    if run.status == QUEUED and run.wake_event_id != event_id:
        priority = policy.lane_priority.get
        mine, asked = priority(run.lane), priority(event_lane or run.lane)
        if event_lane is not None and mine is not None and asked is not None:
            if asked > mine:
                run.lane, run.wake_event_id = event_lane, event_id
    if run.status not in (QUEUED, WAITING) or run.wake_event_id != event_id:
        if run.status == CANCELLED:
            # It may have been the one a released key woke: wake the next.
            wake_next_for_key(
                db,
                tenant_id=tenant_id,
                concurrency_key=run.concurrency_key,
                priorities=policy.lane_priority,
            )
        return CloseWakeUp()
    if oldest_first:
        found = db.execute(
            _older_of_lane(run).with_for_update(skip_locked=True)
        ).first()
        if found is not None:
            run = _change_places(db, run, found[0], found[1], event_id)
    now = _now(db)
    # Held, not refused (D-1558), and before its deadline is looked at: the
    # deadline moves on by the hold, so none runs out because of the pause.
    spec = _spec(run)
    if getattr(spec, "reaches_outside", False) and outside_paused(db):
        held = push(policy.suspended_retry_seconds, DEFERRED_OUTSIDE_PAUSED)
        if run.expires_at is not None:
            run.expires_at += held.until - now
        return held
    if run.status == QUEUED and run.expires_at is not None and run.expires_at <= now:
        _end(db, run, EXPIRED, None, policy)
        return CloseWakeUp()
    if run.due_at > now:
        return PushBack(run.due_at, "not due")
    if tenant_id != PLATFORM and not (is_active or _ORGANISATION_TABLE.is_active)(
        db, tenant_id
    ):
        run.refused_since = None
        _park(db, tenant_id, policy.suspended_retry_seconds)
        return push(policy.suspended_retry_seconds, "tenant suspended")

    refusal = UNKNOWN_TASK if spec is None else None
    if spec is not None:
        try:
            spec.args_model.model_validate(run.args)
        except ValidationError:
            refusal = ARGUMENTS_NOT_ACCEPTED
    if spec is None or refusal is not None:
        assert refusal is not None
        # The wait for a runner that accepts the run starts at the first
        # refusal: a run queued long ago has not been waiting for one.
        first = run.refused_since is None
        run.refused_since = run.refused_since or now
        run.last_error_type = refusal
        waited = now - run.refused_since
        if run.holds_key:
            if first:
                logger.warning("run %s holds its key: %s", run.id, refusal)
        elif run.kind == "job":
            if waited > timedelta(seconds=policy.refuse_after_seconds):
                _end(db, run, FAILED, refusal, policy)
                return CloseWakeUp()
        else:
            if waited > timedelta(seconds=policy.refused_after_seconds):
                _end(db, run, REFUSED, refusal, policy)
                return CloseWakeUp()
            if first:
                # The runs parked behind it must not wait for it.
                db.flush()
                wake_next_for_key(
                    db,
                    tenant_id=tenant_id,
                    concurrency_key=run.concurrency_key,
                    priorities=policy.lane_priority,
                    accepted_only=True,
                )
        return push(policy.unready_retry_seconds, refusal)

    run.refused_since = None
    # The share lock makes the holder's end wait for this decision: its wake-up
    # of the next run then comes after the parking and is not undone by it.
    if run.concurrency_key is not None and db.scalar(
        select(Runs.id)
        .where(
            Runs.tenant_id == tenant_id,
            Runs.concurrency_key == run.concurrency_key,
            Runs.status == RUNNING,
        )
        .with_for_update(read=True)
    ):
        _park(db, tenant_id, policy.busy_retry_max_seconds, key=run.concurrency_key)
        return push(_busy_seconds(db, run, policy), "key busy")
    if run.concurrency_key is not None and _held_behind(db, run):
        return push(_busy_seconds(db, run, policy), "key held")
    if _outranking(db, run, policy.lane_priority) is not None:
        wake_next_for_key(
            db,
            tenant_id=tenant_id,
            concurrency_key=run.concurrency_key,
            priorities=policy.lane_priority,
        )
        return push(policy.busy_retry_seconds, "outranked")
    token = uuid4()
    try:
        with conflict_savepoint(db):
            db.execute(
                update(Runs)
                .where(
                    Runs.tenant_id == tenant_id,
                    Runs.id == run.id,
                    Runs.status.in_((QUEUED, WAITING)),
                )
                .values(
                    status=RUNNING,
                    run_token=token,
                    lease_until=_after(policy.lease_seconds),
                    attempt=Runs.attempt + 1,
                    wake_event_id=None,
                    runner=runner[:200],
                    started_at=func.clock_timestamp(),
                    progress_done=None,
                    progress_total=None,
                )
            )
    except IntegrityError as exc:
        # Another run of the key started between the look and the write.
        diagnostics = getattr(exc.orig, "diag", None)
        if getattr(diagnostics, "constraint_name", None) != _RUNNING_KEY_INDEX:
            raise
        return push(policy.busy_retry_seconds, "key busy")
    db.refresh(run)
    return Started(
        run_id=run.id,
        token=token,
        task=f"{run.module_code}:{run.task_code}",
        spec=spec,
        args=dict(run.args),
        attempt=run.attempt,
        kind=run.kind,
        lane=run.lane,
    )


def lengthen_lease(
    db: Session, *, tenant_id: UUID, run_id: UUID, token: UUID, seconds: float
) -> bool:
    """Before a snapshot job, in a transaction of its own: its row stays locked
    while it runs and can't be renewed, and after a rollback the lease must not
    be long past when the failure is recorded."""
    plane = plane_of(tenant_id)
    Runs = plane.runs
    _require_tenant(db, tenant_id)
    held = db.execute(
        update(Runs)
        .where(
            Runs.tenant_id == tenant_id,
            Runs.id == run_id,
            Runs.status == RUNNING,
            Runs.run_token == token,
        )
        .values(lease_until=_after(seconds))
        .returning(Runs.id)
        .execution_options(synchronize_session=False)
    ).first()
    return held is not None


def lock_run(
    db: Session, *, tenant_id: UUID, run_id: UUID, token: UUID, idle_seconds: int
) -> bool:
    """First in a snapshot job's transaction: nobody changes the run's row until
    it ends (``renew_runs`` passes over it), so ``finish_run`` can still write
    it. ``False`` when the token no longer holds the run.

    The database ends the transaction when it is idle for ``idle_seconds``, the
    job's hard limit, so that a runner whose machine is gone keeps the lock no
    longer than that."""
    plane = plane_of(tenant_id)
    Runs = plane.runs
    _require_tenant(db, tenant_id)
    db.execute(
        select(
            func.set_config(
                "idle_in_transaction_session_timeout",
                str(idle_seconds * 1000),
                True,
            )
        )
    )
    held = db.scalar(
        select(Runs.id)
        .where(
            Runs.tenant_id == tenant_id,
            Runs.id == run_id,
            Runs.status == RUNNING,
            Runs.run_token == token,
        )
        .with_for_update(key_share=True)
    )
    return held is not None


def finish_run(
    db: Session,
    *,
    tenant_id: UUID,
    run_id: UUID,
    token: UUID,
    result: object = None,
    progress: tuple[int, int] | None = None,
    policy: RunPolicy = RunPolicy(),
) -> bool:
    """The last statement of the handler's own transaction. ``False`` means the
    token no longer holds the run: the caller must roll back everything the
    handler did. A stop asked while the handler ran is too late once it has
    returned: its effect may be outside the database, so the run succeeds and
    keeps ``cancel_requested_at``."""
    plane = plane_of(tenant_id)
    Runs = plane.runs
    _require_tenant(db, tenant_id)
    if result is not None:
        try:
            encoded = json.dumps(result, allow_nan=False, ensure_ascii=False)
        except (TypeError, ValueError):
            raise TaskError("the task's result cannot be stored as JSON") from None
        if len(encoded.encode()) > DEFAULT_MAX_ARGS_BYTES or "\\u0000" in encoded:
            raise TaskError("the task's result is too large or holds a NUL")
    last: dict[str, int] = {}
    if progress is not None:
        last = {"progress_done": progress[0], "progress_total": progress[1]}
    db.flush()
    finished = db.execute(
        update(Runs)
        .where(
            Runs.tenant_id == tenant_id,
            Runs.id == run_id,
            Runs.status == RUNNING,
            Runs.run_token == token,
        )
        .values(
            status=SUCCEEDED,
            finished_at=func.clock_timestamp(),
            run_token=None,
            lease_until=None,
            result=result,
            **last,
        )
        .returning(Runs.concurrency_key)
    ).first()
    if finished is None:
        return False
    wake_next_for_key(
        db,
        tenant_id=tenant_id,
        concurrency_key=finished[0],
        priorities=policy.lane_priority,
    )
    return True


def record_progress(
    db: Session,
    *,
    tenant_id: UUID,
    run_id: UUID,
    token: UUID,
    done: int,
    total: int,
) -> bool:
    """What the holder of ``token`` reports of its run. ``False`` when it no
    longer holds it. A locked row raises after a moment: the value is for
    display and is not worth waiting for."""
    plane = plane_of(tenant_id)
    Runs = plane.runs
    _require_tenant(db, tenant_id)
    db.execute(select(func.set_config("lock_timeout", _PROGRESS_LOCK_WAIT, True)))
    written = db.execute(
        update(Runs)
        .where(
            Runs.tenant_id == tenant_id,
            Runs.id == run_id,
            Runs.status == RUNNING,
            Runs.run_token == token,
        )
        .values(progress_done=done, progress_total=total)
        .returning(Runs.id)
        .execution_options(synchronize_session=False)
    ).first()
    return written is not None


def is_retryable(spec: TaskSpec | JobRunSpec, error: BaseException) -> bool:
    """Declared failures, and for a repeatable task a short database fault."""
    if isinstance(error, spec.retry_on):
        return True
    # A command says "busy" to a person; the fault beneath still decides.
    if isinstance(error, ConflictError) and error.code == "busy":
        cause = error.__cause__
        return cause is not None and is_retryable(spec, cause)
    if not spec.safe_to_repeat or not isinstance(error, DBAPIError):
        return False
    if error.connection_invalidated:
        return True
    state = getattr(error.orig, "sqlstate", None)
    if state is None:
        return isinstance(error, OperationalError)
    return state in _TRANSIENT_STATES or str(state).startswith("08")


def fail_run(
    db: Session,
    *,
    tenant_id: UUID,
    run_id: UUID,
    token: UUID,
    error_type: str,
    retryable: bool,
    unknown: bool = False,
    policy: RunPolicy = RunPolicy(),
) -> str:
    """The handler's open transaction is rolled back and it failed (or was stopped on
    request). Returns the new status, or ``STALE``.

    A task that is not safe to repeat may have acted outside the database
    before it failed, so its run is marked for a person to check, whatever the
    error; one stopped on request ends ``failed`` with ``OutcomeUnknown``."""
    _require_tenant(db, tenant_id)
    run = _held(db, tenant_id, run_id, token)
    if run is None:
        return STALE
    spec = _spec(run)
    asked = run.cancel_requested_at is not None
    if unknown:
        # The handler says it cannot tell: no retry, whatever the task allows.
        run.effect_unknown = True
        return _end(db, run, FAILED, OUTCOME_UNKNOWN, policy)
    if spec is None or not spec.safe_to_repeat:
        run.effect_unknown = True
        if asked:
            return _end(db, run, FAILED, OUTCOME_UNKNOWN, policy)
    if asked:
        return _end(db, run, CANCELLED, error_type, policy)
    if spec is not None and retryable and run.attempt < spec.max_attempts:
        run.last_error_type = error_type[:_ERROR_TYPE_MAX]
        delay = _jittered(spec.backoff.delay_seconds(run.attempt), policy)
        return _wait(db, run, delay, policy)
    return _end(db, run, FAILED, error_type, policy)


def postpone_run(
    db: Session,
    *,
    tenant_id: UUID,
    run_id: UUID,
    token: UUID,
    when: datetime | timedelta,
    policy: RunPolicy = RunPolicy(),
) -> str:
    """The handler did nothing and asked to be run at ``when``. The attempt is
    given back. Returns the new status, or ``STALE``. A time at or after the
    run's expiry expires it; asked too often or too far ahead, it fails."""
    _require_tenant(db, tenant_id)
    run = _held(db, tenant_id, run_id, token)
    if run is None:
        return STALE
    if run.cancel_requested_at is not None:
        return _end(db, run, CANCELLED, RETRY_AT, policy)
    now = _now(db)
    delay = when if isinstance(when, timedelta) else when - now
    if delay.total_seconds() > policy.max_postpone_seconds:
        return _end(db, run, FAILED, RETRY_AT_TOO_FAR, policy)
    delay = max(delay, timedelta(seconds=policy.min_postpone_seconds))
    if run.postponed >= policy.max_postponements:
        return _end(db, run, FAILED, RETRY_AT, policy)
    if run.expires_at is not None and now + delay >= run.expires_at:
        return _end(db, run, EXPIRED, RETRY_AT, policy)
    run.postponed += 1
    run.attempt = max(run.attempt - 1, 0)
    run.last_error_type = RETRY_AT
    return _wait(db, run, delay, policy)


def _lose(
    db: Session,
    run: TaskRun,
    *,
    cause: Literal["crash", "interrupted"],
    never_handed: bool,
    policy: RunPolicy,
) -> str:
    spec = _spec(run)
    crashed = cause == "crash"
    # A lost start is neither a success nor a handler failure.
    run.attempt = max(run.attempt - 1, 0)
    if crashed:
        run.crash_count += 1
    if not never_handed and (spec is None or not spec.safe_to_repeat):
        run.effect_unknown = True
        return _end(db, run, FAILED, OUTCOME_UNKNOWN, policy)
    if run.cancel_requested_at is not None:
        return _end(db, run, CANCELLED, None, policy)
    if crashed and run.crash_count >= policy.crash_limit:
        return _end(db, run, FAILED, CRASH_LIMIT, policy)
    if not crashed:
        return _wait(db, run, timedelta(0), policy)
    delay = 30 if spec is None else spec.backoff.delay_seconds(run.crash_count)
    return _wait(db, run, _jittered(delay, policy), policy)


def lost_run(
    db: Session,
    *,
    tenant_id: UUID,
    run_id: UUID,
    token: UUID,
    cause: Literal["crash", "interrupted"],
    never_handed: bool = False,
    policy: RunPolicy = RunPolicy(),
) -> str:
    """The process running it is gone without an outcome. ``never_handed`` only
    when the caller knows the handler was never given the run."""
    _require_tenant(db, tenant_id)
    run = _held(db, tenant_id, run_id, token)
    if run is None:
        return STALE
    return _lose(db, run, cause=cause, never_handed=never_handed, policy=policy)


def renew_runs(
    db: Session,
    *,
    tenant_id: UUID,
    tokens: Collection[UUID],
    policy: RunPolicy = RunPolicy(),
) -> Renewal:
    """Extend the leases of this runner's runs of one tenant, without waiting on
    a locked row."""
    plane = plane_of(tenant_id)
    Runs = plane.runs
    _require_tenant(db, tenant_id)
    wanted = frozenset(tokens)
    if not wanted:
        return Renewal(wanted, wanted, wanted, wanted)
    free = (
        select(Runs.id)
        .where(
            Runs.tenant_id == tenant_id,
            Runs.status == RUNNING,
            Runs.run_token.in_(wanted),
        )
        # Compatible with the key share lock of a running handler's block.
        .with_for_update(key_share=True, skip_locked=True)
    )
    rows = db.execute(
        update(Runs)
        .where(Runs.tenant_id == tenant_id, Runs.id.in_(free))
        # The later one stands: a lease lengthened for a long transaction is
        # not cut back.
        .values(
            lease_until=func.greatest(Runs.lease_until, _after(policy.lease_seconds))
        )
        .returning(Runs.run_token, Runs.cancel_requested_at)
        .execution_options(synchronize_session=False)
    ).all()
    renewed = frozenset(row[0] for row in rows)
    stop = {row[0] for row in rows if row[1] is not None}
    held = set(renewed)
    # A skipped row is read again before it is called lost.
    if wanted - renewed:
        for token, asked in db.execute(
            select(Runs.run_token, Runs.cancel_requested_at).where(
                Runs.tenant_id == tenant_id,
                Runs.status == RUNNING,
                Runs.run_token.in_(wanted - renewed),
            )
        ):
            held.add(token)
            if asked is not None:
                stop.add(token)
    return Renewal(renewed, frozenset(held), frozenset(stop), wanted - held)


def recover_expired(
    db: Session,
    *,
    tenant_id: UUID,
    policy: RunPolicy = RunPolicy(),
    limit: int = 100,
    run_ids: Collection[UUID] | None = None,
) -> tuple[tuple[UUID, str], ...]:
    """Treat each expired lease of this tenant, or of ``run_ids``, as a crash."""
    plane = plane_of(tenant_id)
    Runs = plane.runs
    _require_tenant(db, tenant_id)
    expired = (
        select(Runs)
        .where(
            Runs.tenant_id == tenant_id,
            Runs.status == RUNNING,
            Runs.lease_until < func.clock_timestamp(),
        )
        .order_by(Runs.lease_until, Runs.id)
        .limit(limit)
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    )
    if run_ids is not None:
        expired = expired.where(Runs.id.in_(run_ids))
    outcomes: list[tuple[UUID, str]] = []
    after: tuple[datetime, UUID] | None = None
    while len(outcomes) < limit:
        page = expired
        if after is not None:
            page = page.where(tuple_(Runs.lease_until, Runs.id) > after)
        runs = db.scalars(page).all()
        if not runs:
            break
        for run in runs:
            assert run.lease_until is not None
            after = (run.lease_until, run.id)
            # A runner that does not know the task cannot say whether it is safe
            # to repeat: leave it for one that does, for a while. Such runs must
            # not stand in front of the ones this runner does know.
            if _spec(run) is None and _now(db) - run.lease_until < timedelta(
                seconds=policy.refuse_after_seconds
            ):
                continue
            if len(outcomes) == limit:
                break
            outcome = _lose(db, run, cause="crash", never_handed=False, policy=policy)
            outcomes.append((run.id, outcome))
    return tuple(outcomes)


def rewake_lost_runs(db: Session, *, tenant_id: UUID, limit: int = 100) -> int:
    """Write a new wake-up for each run still waiting to start whose wake-up is
    gone: settled or dead-lettered by someone else, or purged. Without it the run
    never starts, and a job queues no further run while this one stands."""
    plane = plane_of(tenant_id)
    Runs = plane.runs
    Events = plane.events
    _require_tenant(db, tenant_id)
    waiting = (Runs.tenant_id == tenant_id, Runs.status.in_((QUEUED, WAITING)))
    lost = or_(Events.id.is_(None), Events.status.in_(("sent", "dead")))
    candidates = db.scalars(
        select(Runs.id)
        .outerjoin(Events, plane.wakes())
        .where(*waiting, lost)
        .order_by(Runs.id)
        .limit(limit)
    ).all()
    woken = 0
    for run_id in candidates:
        run = db.scalar(
            select(Runs)
            .where(*waiting, Runs.id == run_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        # Looked at again under the lock: it may have started or been woken.
        if run is None or (
            run.wake_event_id is not None
            and db.scalar(select(Events.status).where(Events.id == run.wake_event_id))
            not in (None, "sent", "dead")
        ):
            continue
        add_wake_up(db, run, max(_now(db), run.due_at))
        woken += 1
    return woken


def wake_next_for_key(
    db: Session,
    *,
    tenant_id: UUID,
    concurrency_key: str | None,
    priorities: Mapping[str, int] | None = None,
    accepted_only: bool = False,
) -> UUID | None:
    """Bring forward to now the due run that goes next on a released key: the
    highest lane, then the longest due; a run that was refused, or whose lane
    is not served here, comes last. A key that keeps its order gives the
    earliest queued. A run still waiting out its own retry is not due and is
    left alone. ``accepted_only`` wakes no refused run."""
    plane = plane_of(tenant_id)
    Runs = plane.runs
    Events = plane.events
    _require_tenant(db, tenant_id)
    if concurrency_key is None:
        return None
    wanted = [Runs.refused_since.is_(None)] if accepted_only else []
    row = db.execute(
        select(Runs.id, Runs.wake_event_id)
        .join(
            Events,
            plane.wakes(),
        )
        .where(
            Runs.tenant_id == tenant_id,
            Runs.concurrency_key == concurrency_key,
            Runs.status.in_((QUEUED, WAITING)),
            Runs.due_at <= func.clock_timestamp(),
            Events.status == "pending",
            *wanted,
        )
        .order_by(
            Runs.holds_key.desc(),
            case((Runs.holds_key, Runs.queued_at)),
            Runs.refused_since.is_not(None),
            *(
                [
                    Runs.lane.in_(tuple(priorities)).desc(),
                    case(dict(priorities), value=Runs.lane, else_=0).desc(),
                ]
                if priorities
                else []
            ),
            Runs.due_at,
            Runs.queued_at,
            Runs.id,
        )
        .limit(1)
    ).first()
    if row is None:
        return None
    db.execute(
        update(Events)
        .where(
            plane.of_events(tenant_id),
            Events.id == row[1],
            Events.status == "pending",
        )
        # A run already waiting longer keeps its place.
        .values(available_at=func.least(Events.available_at, func.now()))
        .execution_options(synchronize_session=False)
    )
    woken: UUID = row[0]
    return woken


def close_wake_up(
    db: Session, *, event_id: UUID, worker_id: str, tenant_id: UUID | None = None
) -> bool:
    """Settle the claimed wake-up, on the dispatcher's session: the platform's
    for ``tenant_id=PLATFORM``."""
    return bool(
        db.execute(
            text(
                f"SELECT {plane_of(tenant_id).settle}(:id, :w, 'sent', NULL, 0, NULL)"
            ),
            {"id": str(event_id), "w": worker_id},
        ).scalar()
    )


def push_wake_up(
    db: Session,
    *,
    event_id: UUID,
    worker_id: str,
    until: datetime,
    tenant_id: UUID | None = None,
) -> bool:
    """Give the claimed wake-up back until ``until``. Waiting for the run is not
    a failed delivery, so no attempt is counted."""
    return bool(
        db.execute(
            text(
                f"SELECT {plane_of(tenant_id).settle}"
                "(:id, :w, 'pending', :until, 0, NULL)"
            ),
            {"id": str(event_id), "w": worker_id, "until": until},
        ).scalar()
    )


__all__ = [
    "ARGUMENTS_NOT_ACCEPTED",
    "CRASH_LIMIT",
    "OUTCOME_UNKNOWN",
    "RETRY_AT",
    "STALE",
    "UNKNOWN_TASK",
    "FAILED",
    "WAITING",
    "CloseWakeUp",
    "JobArgs",
    "JobRunSpec",
    "PushBack",
    "Renewal",
    "RunPolicy",
    "Started",
    "close_wake_up",
    "expired_runs",
    "fail_run",
    "finish_run",
    "install_job_specs",
    "is_retryable",
    "lengthen_lease",
    "lock_run",
    "lost_run",
    "rewake_lost_runs",
    "postpone_run",
    "push_wake_up",
    "record_progress",
    "recover_expired",
    "renew_runs",
    "start_run",
    "wake_next_for_key",
    "yield_turn",
]
