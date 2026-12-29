"""Queue, read and cancel runs of declared tasks.

Every function works in the caller's transaction and never commits: queueing a
task is part of the change that asked for it. The run row decides what happens;
the outbox event only wakes a runner, on one event type per lane.

A task is named ``"<module code>:<task code>"`` and must be declared by an
installed module (``ModuleManifest.tasks``). Error messages name fields and
types, never argument values.

Arguments are stored as readable JSON: pass the id of a secret and read it in
the handler. All times are compared in, and default to, the database's clock.

A ``dedupe_key`` joins only a run that has not started (``queued``): a change
made after a run began is never lost in it. ``concurrency_key`` is what keeps
two runs from overlapping.

A task that declares ``on_failed`` owes that task a run when its own ends without
success: it is written in the save that ends the run, so it is never lost. It
runs at least once, is tried again after any error up to its ``max_attempts``
and cannot be cancelled where its module is installed; one that still fails is
shown on the runs page as failed, as long as ended runs are kept.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Collection, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import Any, Final, Protocol
from uuid import UUID, uuid4

from dotmac_kernel.audit_record import audience_asking, person_asking
from dotmac_kernel.file_origin import from_a_file, loading_a_file, planned_for_later
from dotmac_kernel.jobs import JobSpecError, RunFailed, TaskSpec, validate_lane
from dotmac_kernel.messaging.handlers import install_task_road
from dotmac_kernel.outbox_event_types import active_outbox_event_types
from dotmac_kernel.transactions import conflict_savepoint
from pydantic import BaseModel, ValidationError
from sqlalchemy import Select, func, select, update
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from dotmac_durable_timers.models import TaskRun
from dotmac_durable_timers.planes import PLATFORM, plane_of

MODULE_CODE: Final[str] = "durable_timers"
TASK_EVENT_FAMILY: Final[str] = "durable_timers.task_due."
#: Declared default for the largest argument object, as stored JSON.
DEFAULT_MAX_ARGS_BYTES: Final[int] = 16 * 1024
MAX_LIST_LIMIT: Final[int] = 500
_KEY_MAX: Final[int] = 200
_REQUESTED_BY_MAX: Final[int] = 255
#: What an end signal adds to the arguments of the run it is about.
_SIGNAL_EXTRA_BYTES: Final[int] = 1024
_DEDUPE_INDEX: Final[str] = "uq_task_runs_queued_dedupe"
_INSERT_TRIES: Final[int] = 3

QUEUED: Final[str] = "queued"
RUNNING: Final[str] = "running"
WAITING: Final[str] = "waiting"
SUCCEEDED: Final[str] = "succeeded"
FAILED: Final[str] = "failed"
CANCELLED: Final[str] = "cancelled"
EXPIRED: Final[str] = "expired"
#: The runner did not accept the run; nothing was done.
REFUSED: Final[str] = "refused"
ACTIVE_STATUSES: Final[tuple[str, ...]] = (QUEUED, RUNNING, WAITING)

# The last error type of a run whose effect may or may not have happened.
OUTCOME_UNKNOWN: Final[str] = "OutcomeUnknown"

CANCEL_DONE: Final[str] = "cancelled"
CANCEL_REQUESTED: Final[str] = "requested"
CANCEL_NOT_ACTIVE: Final[str] = "not_active"
CANCEL_NOT_FOUND: Final[str] = "not_found"


class TaskError(ValueError):
    """A task could not be queued as asked."""


@dataclass(frozen=True, slots=True)
class TaskRunView:
    """What a caller may read about a run. Arguments appear by name only."""

    id: UUID
    task: str
    lane: str
    kind: str
    status: str
    arg_names: tuple[str, ...]
    requested_by: str | None
    queued_at: datetime
    due_at: datetime
    expires_at: datetime | None
    started_at: datetime | None
    finished_at: datetime | None
    attempt: int
    crash_count: int
    step_no: int
    # Times a handler asked to be run later.
    postponed: int
    progress_done: int | None
    progress_total: int | None
    result: object | None
    last_error_type: str | None
    cancel_requested_at: datetime | None
    # What staff must be told before they do the work again; a task screen
    # shows it as it stands.
    note: str | None
    checked_at: datetime | None
    checked_by: str | None


EFFECT_UNKNOWN_NOTE: Final[str] = (
    "The work did not finish. Its effect may already have happened: "
    "check before doing it again."
)
STOP_TOO_LATE_NOTE: Final[str] = "A stop was asked, but the work had already been done."


REFUSED_NOTE: Final[str] = (
    "The work was not started: the runner did not accept it. Nothing was done; "
    "it can be repeated."
)
TOO_FAR_NOTE: Final[str] = (
    "The work asked to be run later than this app allows, so it was ended."
)
HOLDS_KEY_NOTE: Final[str] = (
    "This work cannot be started. Later work on the same key waits until it is "
    "accepted or cancelled."
)


def _note(run: TaskRun) -> str | None:
    if run.status == REFUSED:
        return REFUSED_NOTE
    if run.status == FAILED and run.last_error_type == "RetryAtTooFar":
        return TOO_FAR_NOTE
    if run.holds_key and run.refused_since and run.status in (QUEUED, WAITING):
        return HOLDS_KEY_NOTE
    if run.status == FAILED and run.effect_unknown:
        return EFFECT_UNKNOWN_NOTE
    if run.status == SUCCEEDED and run.cancel_requested_at is not None:
        return STOP_TOO_LATE_NOTE
    return None


def task_event_type(lane: str) -> str:
    validate_lane(lane)
    return f"{TASK_EVENT_FAMILY}{lane}.v1"


def _declared(task: str) -> tuple[str, TaskSpec]:
    module_code, separator, task_code = task.partition(":")
    spec = (
        active_outbox_event_types().task(module_code, task_code) if separator else None
    )
    if spec is None:
        raise TaskError(f"no installed module declares task {task!r}")
    return module_code, spec


def _arguments(
    task: str, spec: TaskSpec, args: BaseModel | Mapping[str, object]
) -> dict[str, object]:
    if isinstance(args, BaseModel) and not isinstance(args, spec.args_model):
        raise TaskError(
            f"task {task!r} takes {spec.args_model.__name__}, not {type(args).__name__}"
        )
    try:
        model = spec.args_model.model_validate(args)
    except ValidationError as exc:
        fields = sorted(
            {".".join(str(p) for p in e["loc"]) or "arguments" for e in exc.errors()}
        )
        raise TaskError(
            f"task {task!r} arguments not accepted: {', '.join(fields)}"
        ) from None
    values = model.model_dump(mode="json")
    for field, value in values.items():
        if _has_nul(field) or _has_nul(value):
            raise TaskError(f"task {task!r} argument {field!r} holds a NUL character")
    try:
        encoded = json.dumps(values, allow_nan=False, ensure_ascii=False).encode()
    except ValueError:
        raise TaskError(
            f"task {task!r} arguments hold a number or text that cannot be stored"
        ) from None
    limit = DEFAULT_MAX_ARGS_BYTES
    if spec.args_model is RunFailed:
        # It wraps the arguments of another run, which may be at the limit.
        limit += _SIGNAL_EXTRA_BYTES
    if len(encoded) > limit:
        raise TaskError(f"task {task!r} arguments exceed {limit} bytes")
    try:
        read_back = spec.args_model.model_validate(json.loads(encoded))
        same = read_back.model_dump(mode="json") == values
    except ValidationError:
        same = False
    if not same:
        raise TaskError(
            f"task {task!r} arguments do not read back as they were given "
            "(check field aliases and serialisers)"
        )
    return values


def _has_nul(value: object) -> bool:
    if isinstance(value, str):
        return "\x00" in value
    if isinstance(value, Mapping):
        return any(_has_nul(k) or _has_nul(v) for k, v in value.items())
    if isinstance(value, list | tuple):
        return any(_has_nul(v) for v in value)
    return False


def _text(name: str, value: str | None, limit: int = _KEY_MAX) -> str | None:
    if value is not None and (not 0 < len(value) <= limit or "\x00" in value):
        raise TaskError(f"{name} must be 1-{limit} characters and hold no NUL")
    return value


def _of_a_load(dedupe_key: str) -> str:
    """A load's work joins only a load's work. Shared with other work, one of
    the two would lose or gain the mark, and a loaded record could be told."""
    marked = f"file\x1f{dedupe_key}"
    if len(marked) <= _KEY_MAX:
        return marked
    return f"file\x1f{sha256(dedupe_key.encode()).hexdigest()}"


def queue_job_run(
    db: Session,
    *,
    tenant_id: UUID,
    module_code: str,
    job_code: str,
    lane: str,
    args: Mapping[str, object],
) -> UUID | None:
    """Queue the run of a due scheduled job, or ``None`` while an earlier run
    of that job has not ended."""
    plane = plane_of(tenant_id)
    Runs = plane.runs
    active = db.scalar(
        select(Runs.id)
        .where(
            Runs.tenant_id == tenant_id,
            Runs.kind == "job",
            Runs.module_code == module_code,
            Runs.task_code == job_code,
            Runs.status.in_(ACTIVE_STATUSES),
        )
        .limit(1)
    )
    if active is not None:
        return None
    now: datetime = db.execute(select(func.now())).scalar_one()
    run = Runs(
        id=uuid4(),
        tenant_id=tenant_id,
        kind="job",
        module_code=module_code,
        task_code=job_code,
        lane=lane,
        args=dict(args),
        status=QUEUED,
        queued_at=now,
        due_at=now,
        attempt=0,
        crash_count=0,
        step_no=0,
    )
    db.add(run)
    db.flush()
    add_wake_up(db, run, now)
    return run.id


def _join_queued(
    db: Session,
    *,
    tenant_id: UUID,
    module_code: str,
    task_code: str,
    dedupe_key: str,
    values: Mapping[str, object],
    due_at: datetime,
    expires_at: datetime | None,
    lane: str,
    requester: tuple[str | None, str | None] | None = None,
) -> UUID | None:
    """The not-yet-started run of this key, locked until the caller commits so
    that no runner can start it without the caller's changes."""
    plane = plane_of(tenant_id)
    Runs = plane.runs
    Events = plane.events
    query = select(Runs).where(
        Runs.tenant_id == tenant_id,
        Runs.module_code == module_code,
        Runs.task_code == task_code,
        Runs.dedupe_key == dedupe_key,
        Runs.status == QUEUED,
    )
    seen = db.scalar(query.execution_options(populate_existing=True))
    if seen is None:
        return None

    # The run keeps the later expiry, and none wins over any: a request must
    # not be lost because the run it joined expires first.
    def outlives(current: datetime | None) -> bool:
        return current is not None and (expires_at is None or expires_at > current)

    # A share lock lets joiners through together; changing the run needs more.
    moves = outlives(seen.expires_at) or due_at < seen.due_at
    run = db.scalar(
        query.with_for_update(read=not moves).execution_options(populate_existing=True)
    )
    if run is None:
        return None
    if run.args != values:
        raise TaskError(
            f"a queued run of {module_code}:{task_code} with this dedupe_key has "
            "different arguments"
        )
    if requester is not None and requester != (
        run.requested_by,
        run.requested_audience,
    ):
        raise TaskError(
            f"a queued run of {module_code}:{task_code} with this dedupe_key was "
            "asked for by somebody else"
        )
    if lane != run.lane:
        # A second chance to start, in the lane this request wants. Which lane
        # is higher is the runner's setting, so the run itself stays put here.
        _wake(db, run, lane, min(due_at, run.due_at))
    if outlives(run.expires_at):
        run.expires_at = expires_at
        db.flush()
    if due_at < run.due_at:
        run.due_at = due_at
        db.execute(
            update(Events)
            .where(
                plane.of_events(tenant_id),
                Events.id == run.wake_event_id,
                Events.status == "pending",
            )
            .values(available_at=due_at)
        )
        db.flush()
    return run.id


@dataclass(frozen=True, slots=True)
class TaskRunContext:
    """The third argument of a task handler. ``idempotency_key`` is the same for
    every attempt of one run; use it to dedupe an external effect."""

    tenant_id: UUID
    run_id: UUID
    task: str
    attempt: int
    idempotency_key: str
    report: Callable[[int, int], None] | None = dataclass_field(
        default=None, repr=False, compare=False
    )

    def progress(self, done: int, total: int) -> None:
        """How far this attempt has come, for display only: a module's own saved
        position decides where to resume. Never fails and never waits for the
        database; a value may be shown late or not at all."""
        if self.report is not None:
            self.report(done, total)


class TaskSessions(Protocol):
    """What the handler of an ``own_session`` task gets instead of a session,
    for work that talks to a device or a provider.

    Each ``with sessions.transaction() as db:`` block is one short transaction
    bound to the organisation. It commits when the block ends and the
    connection is released, so: read, leave the block, talk, then open another
    to write. Take plain values out of a block, not objects. The database ends
    a transaction that is left idle, so talking inside a block fails."""

    def transaction(self) -> AbstractContextManager[Session]: ...


class OutcomeUnknown(Exception):
    """Raised by a handler that cannot tell whether the other side did the work:
    a request was sent and no certain answer came back. The run fails, is not
    tried again, and waits for a person to check it."""


class RetryAt(Exception):
    """Raised by a handler when the other side certainly did nothing and said
    when to ask again: an instant, or how long to wait. The run waits until
    then. No attempt is used, so a task that is not safe to repeat may raise it
    too; raise it only when nothing was done. The runner limits how often and
    how far ahead."""

    def __init__(self, when: datetime | timedelta) -> None:
        if isinstance(when, datetime) and when.utcoffset() is None:
            raise TaskError("RetryAt needs a timezone-aware instant")
        if not isinstance(when, datetime | timedelta):
            raise TaskError("RetryAt takes an instant or a length of time")
        super().__init__("retry later")
        self.when = when


def add_wake_up(db: Session, run: TaskRun, at: datetime) -> None:
    """Write the event that wakes a runner for ``run`` at ``at``."""
    run.wake_event_id = _wake(db, run, run.lane, at)
    db.flush()


def _wake(db: Session, run: TaskRun, lane: str, at: datetime) -> UUID:
    with loading_a_file(getattr(run, "from_a_file", False)):
        event = plane_of(run.tenant_id).enqueue(
            db,
            run.tenant_id,
            event_type=task_event_type(lane),
            payload={"run_id": str(run.id), "step_no": run.step_no},
            correlation_id=run.correlation_id or str(run.id),
        )
    event.available_at = at
    db.flush()
    woken: UUID = event.id
    return woken


def enqueue_task(
    db: Session,
    *,
    tenant_id: UUID,
    task: str,
    args: BaseModel | Mapping[str, object],
    lane: str | None = None,
    run_at: datetime | None = None,
    dedupe_key: str | None = None,
    expires_at: datetime | None = None,
    correlation_id: str | None = None,
) -> UUID:
    """Write the run and its wake-up in ``db``'s transaction and return the run
    id. With a ``dedupe_key`` whose run has not started, join that run instead,
    bringing it forward if this request wants it earlier."""
    if tenant_id == PLATFORM:
        raise TaskError("a task is an organisation's work; the platform runs jobs")
    if from_a_file() and run_at and run_at.tzinfo and run_at > datetime.now(UTC):
        # for a moment still to come it is ordinary work, under the ordinary key;
        # what the caller has pending is still the load's, so it is saved first
        db.flush()
        with planned_for_later():
            return enqueue_task(
                db,
                tenant_id=tenant_id,
                task=task,
                args=args,
                lane=lane,
                run_at=run_at,
                dedupe_key=dedupe_key,
                expires_at=expires_at,
                correlation_id=correlation_id,
            )
    plane = plane_of(tenant_id)
    Runs = plane.runs
    module_code, spec = _declared(task)
    values = _arguments(task, spec, args)
    for name, instant in (("run_at", run_at), ("expires_at", expires_at)):
        if instant is not None and instant.utcoffset() is None:
            raise TaskError(f"{name} must be timezone-aware")
    dedupe_key = _text("dedupe_key", dedupe_key)
    if dedupe_key is not None and from_a_file():
        dedupe_key = _of_a_load(dedupe_key)
    # who asked is the person the session asks as, never something a caller says
    requested_by = _text("requested_by", person_asking(db), _REQUESTED_BY_MAX)
    asked_as = audience_asking(db)
    # a run that acts for its requester is one person's: nobody else joins it
    own_run = spec.acts_for == "requester"
    # The wake-up event's column is the narrower one.
    correlation_id = _text("correlation_id", correlation_id)
    concurrency_key = _text(
        "concurrency_key",
        None if spec.concurrency_key is None else spec.concurrency_key.format(**values),
    )
    if lane is not None:
        try:
            validate_lane(lane)
        except JobSpecError as exc:
            raise TaskError(str(exc)) from None
    lane = lane or spec.lane
    event_type = task_event_type(lane)
    if active_outbox_event_types().claimant(event_type) != MODULE_CODE:
        raise TaskError(f"module {MODULE_CODE!r} is not installed in this process")

    # The caller's own pending changes fail as the caller's, not as ours.
    db.flush()
    # Order within a strict key must also hold inside one transaction.
    clock = func.clock_timestamp() if spec.strict_key_order else func.now()
    queued_at: datetime = db.execute(select(clock)).scalar_one()
    due_at = run_at or queued_at
    if expires_at is not None and expires_at <= due_at:
        raise TaskError("expires_at must be after the run is due")

    failed_lane = None
    if spec.on_failed is not None:
        failed_lane = _declared(f"{module_code}:{spec.on_failed}")[1].lane

    run_id = uuid4()
    for attempt in range(_INSERT_TRIES):
        if dedupe_key is not None:
            joined = _join_queued(
                db,
                tenant_id=tenant_id,
                module_code=module_code,
                task_code=spec.code,
                dedupe_key=dedupe_key,
                values=values,
                due_at=due_at,
                expires_at=expires_at,
                lane=lane,
                requester=(requested_by, asked_as) if own_run else None,
            )
            if joined is not None:
                return joined
        run = Runs(
            id=run_id,
            tenant_id=tenant_id,
            kind="task",
            module_code=module_code,
            task_code=spec.code,
            lane=lane,
            args=values,
            requested_by=requested_by,
            requested_audience=asked_as,
            correlation_id=correlation_id,
            dedupe_key=dedupe_key,
            concurrency_key=concurrency_key,
            holds_key=spec.strict_key_order,
            on_failed=spec.on_failed,
            on_failed_lane=failed_lane,
            status=QUEUED,
            queued_at=queued_at,
            due_at=due_at,
            expires_at=expires_at,
            attempt=0,
            crash_count=0,
            step_no=0,
        )
        try:
            with conflict_savepoint(db):
                db.add(run)
                db.flush()
            break
        except IntegrityError as exc:
            # Another transaction queued the key first; look for its run again.
            diagnostics = getattr(exc.orig, "diag", None)
            if (
                attempt == _INSERT_TRIES - 1
                or getattr(diagnostics, "constraint_name", None) != _DEDUPE_INDEX
            ):
                raise
    add_wake_up(db, run, due_at)
    return run_id


def queue_failure_signal(db: Session, run: TaskRun) -> None:
    """In the save that ends ``run`` without success: queue what it owes its
    ``on_failed``. Nothing here may refuse, or the run could not end: the
    arguments are not limited again, and a task this process does not know is
    queued without a concurrency key."""
    if run.on_failed is None:
        return
    assert run.on_failed_lane is not None
    plane = plane_of(run.tenant_id)
    Runs = plane.runs
    args = RunFailed(
        run_id=run.id,
        args=dict(run.args),
        status=run.status,
        error_type=run.last_error_type,
        started=run.started_at is not None,
    ).model_dump(mode="json")
    spec = active_outbox_event_types().task(run.module_code, run.on_failed)
    key = None
    if spec is not None and spec.concurrency_key is not None:
        key = spec.concurrency_key.format(**args)[:_KEY_MAX]
    strict = spec is not None and spec.strict_key_order
    clock = func.clock_timestamp() if strict else func.now()
    queued_at: datetime = db.execute(select(clock)).scalar_one()
    signal = Runs(
        id=uuid4(),
        tenant_id=run.tenant_id,
        kind="task",
        module_code=run.module_code,
        task_code=run.on_failed,
        lane=run.on_failed_lane,
        args=args,
        correlation_id=run.correlation_id,
        concurrency_key=key,
        holds_key=strict,
        status=QUEUED,
        queued_at=queued_at,
        due_at=queued_at,
        attempt=0,
        crash_count=0,
        step_no=0,
    )
    with loading_a_file(getattr(run, "from_a_file", False)):
        db.add(signal)
        db.flush()
    add_wake_up(db, signal, queued_at)


def cancelled_by_owner(kind: str, task: str) -> bool:
    """Whether only the owning module may cancel a run of ``task``."""
    module_code, _, code = task.partition(":")
    if kind != "task":
        return False
    spec = active_outbox_event_types().task(module_code, code)
    return spec is not None and spec.cancel == "owner"


def _view(run: TaskRun) -> TaskRunView:
    return TaskRunView(
        id=run.id,
        task=f"{run.module_code}:{run.task_code}",
        lane=run.lane,
        kind=run.kind,
        status=run.status,
        arg_names=tuple(sorted(run.args)),
        requested_by=run.requested_by,
        queued_at=run.queued_at,
        due_at=run.due_at,
        expires_at=run.expires_at,
        started_at=run.started_at,
        finished_at=run.finished_at,
        attempt=run.attempt,
        crash_count=run.crash_count,
        step_no=run.step_no,
        postponed=run.postponed,
        progress_done=run.progress_done,
        progress_total=run.progress_total,
        result=run.result,
        last_error_type=run.last_error_type,
        cancel_requested_at=run.cancel_requested_at,
        note=_note(run),
        checked_at=run.checked_at,
        checked_by=run.checked_by,
    )


def get_run(db: Session, *, tenant_id: UUID, run_id: UUID) -> TaskRunView | None:
    plane = plane_of(tenant_id)
    Runs = plane.runs
    run = db.scalar(select(Runs).where(Runs.tenant_id == tenant_id, Runs.id == run_id))
    return None if run is None else _view(run)


def list_runs(
    db: Session,
    *,
    tenant_id: UUID,
    task: str | None = None,
    lane: str | None = None,
    status: str | None = None,
    statuses: Collection[str] | None = None,
    queued_before: datetime | None = None,
    limit: int = 100,
) -> tuple[TaskRunView, ...]:
    """Newest first. ``queued_before`` pages backwards."""
    plane = plane_of(tenant_id)
    Runs = plane.runs
    if not 1 <= limit <= MAX_LIST_LIMIT:
        raise TaskError(f"limit must be 1-{MAX_LIST_LIMIT}")
    query = select(Runs).where(Runs.tenant_id == tenant_id)
    if task is not None:
        module_code, _, task_code = task.partition(":")
        query = query.where(
            Runs.module_code == module_code, Runs.task_code == task_code
        )
    if lane is not None:
        query = query.where(Runs.lane == lane)
    if status is not None:
        query = query.where(Runs.status == status)
    if statuses is not None:
        query = query.where(Runs.status.in_(tuple(statuses)))
    if queued_before is not None:
        query = query.where(Runs.queued_at < queued_before)
    query = query.order_by(Runs.queued_at.desc(), Runs.id).limit(limit)
    return tuple(_view(run) for run in db.scalars(query))


def count_runs(db: Session, *, tenant_id: UUID) -> dict[str, int]:
    """How many runs have each status."""
    plane = plane_of(tenant_id)
    Runs = plane.runs
    rows = db.execute(
        select(Runs.status, func.count())
        .where(Runs.tenant_id == tenant_id)
        .group_by(Runs.status)
    )
    return dict(rows.tuples().all())


def count_unknown_outcomes(db: Session, *, tenant_id: UUID) -> int:
    """How many runs ``list_unknown_outcomes`` would give, without its limit."""
    plane = plane_of(tenant_id)
    Runs = plane.runs
    return db.execute(
        select(func.count()).select_from(Runs).where(*_unknown(tenant_id))
    ).scalar_one()


def _unknown(tenant_id: UUID) -> tuple[Any, ...]:
    plane = plane_of(tenant_id)
    Runs = plane.runs
    return (
        Runs.tenant_id == tenant_id,
        Runs.status == FAILED,
        Runs.effect_unknown,
        Runs.checked_at.is_(None),
    )


def list_unknown_outcomes(
    db: Session,
    *,
    tenant_id: UUID,
    queued_before: datetime | None = None,
    limit: int = 100,
) -> tuple[TaskRunView, ...]:
    """The runs a person must still check: work that is not safe to repeat failed
    or stopped, and may have had its effect. Newest first. Such a run is not
    purged until ``mark_outcome_checked``."""
    plane = plane_of(tenant_id)
    Runs = plane.runs
    if not 1 <= limit <= MAX_LIST_LIMIT:
        raise TaskError(f"limit must be 1-{MAX_LIST_LIMIT}")
    query = select(Runs).where(*_unknown(tenant_id))
    if queued_before is not None:
        query = query.where(Runs.queued_at < queued_before)
    query = query.order_by(Runs.queued_at.desc(), Runs.id).limit(limit)
    return tuple(_view(run) for run in db.scalars(query))


def mark_outcome_checked(
    db: Session, *, tenant_id: UUID, run_id: UUID, checked_by: str
) -> bool:
    """A person has checked what a run with an unknown outcome did. ``False``
    when there is nothing to mark, including a run already marked: the first
    name stays. The run is purged the usual time after the mark."""
    plane = plane_of(tenant_id)
    Runs = plane.runs
    who = checked_by.strip()
    if not who or len(who) > _REQUESTED_BY_MAX:
        raise TaskError("checked_by must name who checked")
    marked = db.execute(
        update(Runs)
        .where(
            Runs.tenant_id == tenant_id,
            Runs.id == run_id,
            Runs.status == FAILED,
            Runs.effect_unknown,
            Runs.checked_at.is_(None),
        )
        .values(checked_at=func.now(), checked_by=who)
        .returning(Runs.id)
    ).first()
    return marked is not None


def _held_briefly(db: Session, held: Select[tuple[TaskRun]]) -> TaskRun | None:
    """A running job's row, without waiting for a job that holds it until it
    ends (``JobSpec.snapshot``)."""
    try:
        with db.begin_nested():
            db.execute(select(func.set_config("lock_timeout", "2s", True)))
            return db.scalar(held)
    except OperationalError as error:
        if getattr(error.orig, "sqlstate", None) != "55P03":
            raise
        raise TaskError("This job can't be stopped; it ends by itself") from None


def cancel_run(db: Session, *, tenant_id: UUID, run_id: UUID) -> str:
    """A queued or waiting run ends at once; a running one is asked to stop.
    Refused, with nothing stored, for a task with ``cancel="owner"``."""
    plane = plane_of(tenant_id)
    Runs = plane.runs
    held = (
        select(Runs)
        .where(Runs.tenant_id == tenant_id, Runs.id == run_id)
        # Not a key lock: an open block of the run's handler holds its key.
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )
    running_job = db.scalar(
        select(Runs.id).where(
            Runs.tenant_id == tenant_id,
            Runs.id == run_id,
            Runs.kind == "job",
            Runs.status == RUNNING,
        )
    )
    if running_job is None:
        run = db.scalar(held)
    else:
        run = _held_briefly(db, held)
    if run is None:
        return CANCEL_NOT_FOUND
    if cancelled_by_owner(run.kind, f"{run.module_code}:{run.task_code}"):
        raise TaskError("only the module that owns this task can cancel it")
    if run.status not in ACTIVE_STATUSES:
        return CANCEL_NOT_ACTIVE
    instant: datetime = db.execute(select(func.now())).scalar_one()
    run.cancel_requested_at = run.cancel_requested_at or instant
    outcome = CANCEL_REQUESTED
    if run.status != RUNNING:
        run.status = CANCELLED
        run.finished_at = instant
        outcome = CANCEL_DONE
    db.flush()
    if outcome == CANCEL_DONE:
        queue_failure_signal(db, run)
    if outcome == CANCEL_DONE and run.holds_key:
        # Function-local: execution imports this module.
        from dotmac_durable_timers.execution import wake_next_for_key

        wake_next_for_key(db, tenant_id=tenant_id, concurrency_key=run.concurrency_key)
    return outcome


def repeat_run(db: Session, *, tenant_id: UUID, run_id: UUID) -> UUID | None:
    """Queue the work of a refused run again, once. ``None`` when that was
    already done. The caller records who asked."""
    plane = plane_of(tenant_id)
    Runs = plane.runs
    run = db.scalar(
        select(Runs)
        .where(Runs.tenant_id == tenant_id, Runs.id == run_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if run is None or run.status != REFUSED:
        raise TaskError("only a refused run can be repeated")
    if db.scalar(
        select(Runs.id)
        .where(Runs.tenant_id == tenant_id, Runs.parent_run_id == run_id)
        .limit(1)
    ):
        return None
    with loading_a_file(getattr(run, "from_a_file", False)):
        again = enqueue_task(
            db,
            tenant_id=tenant_id,
            task=f"{run.module_code}:{run.task_code}",
            args=run.args,
            lane=run.lane,
            correlation_id=run.correlation_id,
        )
    db.execute(
        update(Runs)
        .where(Runs.tenant_id == tenant_id, Runs.id == again)
        .values(parent_run_id=run_id)
    )
    return again


def _queue_for_event(
    db: Session, tenant_id: UUID, task: str, args: dict[str, object], key: str
) -> None:
    """An event's task (`EventHandlerSpec.task`): queued in the relay's save."""
    enqueue_task(db, tenant_id=tenant_id, task=task, args=args, dedupe_key=key)


install_task_road(_queue_for_event)


__all__ = [
    "ACTIVE_STATUSES",
    "CANCELLED",
    "CANCEL_DONE",
    "CANCEL_NOT_ACTIVE",
    "CANCEL_NOT_FOUND",
    "CANCEL_REQUESTED",
    "DEFAULT_MAX_ARGS_BYTES",
    "EXPIRED",
    "HOLDS_KEY_NOTE",
    "REFUSED",
    "REFUSED_NOTE",
    "TOO_FAR_NOTE",
    "FAILED",
    "MAX_LIST_LIMIT",
    "OUTCOME_UNKNOWN",
    "QUEUED",
    "RUNNING",
    "SUCCEEDED",
    "TASK_EVENT_FAMILY",
    "WAITING",
    "OutcomeUnknown",
    "RetryAt",
    "TaskError",
    "TaskRunContext",
    "TaskRunView",
    "TaskSessions",
    "add_wake_up",
    "cancel_run",
    "cancelled_by_owner",
    "enqueue_task",
    "get_run",
    "list_runs",
    "list_unknown_outcomes",
    "mark_outcome_checked",
    "queue_failure_signal",
    "queue_job_run",
    "repeat_run",
    "task_event_type",
]
