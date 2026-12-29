"""The child process that runs handlers, one run at a time.

It loads the assembly, reports ready, and then for each run it is given: opens
that tenant's session, calls the handler, finishes the run as the last statement
of the same transaction, and commits. The handler may not commit or roll back.
If the run was taken away or a stop was asked, everything the handler wrote is
rolled back. It holds no database connection between runs.

Progress a handler reports goes to the parent, which writes it: the handler
waits for no database and no failed write reaches it.

The handler of an ``own_session`` task opens its own short transactions, each
only while its run is still held, and holds no connection between them. What a
block committed stays; the run is finished in a transaction of its own.

An error while committing ends the process: only the run's row can say what
happened, and the parent reads it.
"""

from __future__ import annotations

import json
import logging
import signal
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from datetime import datetime
from functools import wraps
from types import FrameType
from typing import Any, Final, Protocol
from uuid import UUID

from dotmac_kernel.audit_record import claimed_run, job_run, run_requester
from dotmac_kernel.child_process import Channel, ChildInterrupted
from dotmac_kernel.file_origin import loading_a_file
from dotmac_kernel.jobs import TaskSpec, resolve_task_handler
from dotmac_kernel.module_choice import owing_call
from dotmac_kernel.needs import noting, save_notes
from dotmac_kernel.outbox_event_types import active_outbox_event_types
from dotmac_kernel.planes import ModulePlane
from dotmac_kernel.session_runtime import DatabaseRuntime
from sqlalchemy import event, func, select, text
from sqlalchemy.engine import Engine, ExceptionContext, make_url
from sqlalchemy.exc import DBAPIError, InvalidRequestError
from sqlalchemy.orm import Session, SessionTransaction

from dotmac_durable_timers.execution import (
    JobRunSpec,
    RunPolicy,
    finish_run,
    is_retryable,
    lengthen_lease,
    lock_run,
)
from dotmac_durable_timers.job_runs import call_own_session_job, run_job
from dotmac_durable_timers.jobs import JobCatalogue, JobOutcome
from dotmac_durable_timers.limits import Retention
from dotmac_durable_timers.organisations import PrepareSession
from dotmac_durable_timers.planes import PLATFORM, open_session, plane_of
from dotmac_durable_timers.tasks import (
    OUTCOME_UNKNOWN,
    RUNNING,
    OutcomeUnknown,
    RetryAt,
    TaskRunContext,
)

logger = logging.getLogger("dotmac_durable_timers.worker")

SUCCEEDED: Final[str] = "succeeded"
FAILED: Final[str] = "failed"
REFUSED: Final[str] = "refused"
INTERRUPTED: Final[str] = "interrupted"
POSTPONED: Final[str] = "postponed"
EXIT_COMMIT_FAILED: Final[int] = 75
#: A progress message waits no longer than this for a parent that reads nothing.
_SEND_SECONDS: Final[float] = 0.05
_PROGRESS_MAX: Final[int] = 2**31 - 1
#: The largest run message: arguments are limited well below this.
MAX_MESSAGE: Final[int] = 1 << 20
#: How long a statement may go on after its process was killed.
_CONNECTION_OPTIONS: Final[dict[str, str]] = {
    "keepalives": "1",
    "keepalives_idle": "30",
    "keepalives_interval": "10",
    "keepalives_count": "3",
}
_CHECK_CONNECTION: Final[str] = "-c client_connection_check_interval=5s"


class HandlerCommitted(RuntimeError):
    """The handler committed or rolled back its own transaction."""


class CommitFailed(RuntimeError):
    """The commit of a finished run raised; its outcome is unknown here."""


class WrongOrganisation(Exception):
    pass


class _Refused(Exception):
    pass


class TenantSessions(Protocol):
    def tenant_session(self, tenant_id: object) -> AbstractContextManager[Session]: ...

    # Used only where the platform's jobs run.
    def platform_session(self) -> AbstractContextManager[Session]: ...

    def snapshot_session(
        self, tenant_id: object
    ) -> AbstractContextManager[Session]: ...


class PreparedSessions:
    """The sessions of a child: each one made ready by the application before a
    handler has it. What the application does there may fail the run, never move
    it to another organisation."""

    def __init__(self, runtime: TenantSessions, prepare: PrepareSession) -> None:
        self._runtime = runtime
        self._prepare = prepare

    @contextmanager
    def tenant_session(self, tenant_id: object) -> Iterator[Session]:
        with self._runtime.tenant_session(tenant_id) as db:
            assert isinstance(tenant_id, UUID)
            self._prepare(db, tenant_id)
            if db.scalar(select(func.app_current_tenant_id())) != tenant_id:
                raise WrongOrganisation("the prepared session is not this run's")
            yield db

    @contextmanager
    def snapshot_session(self, tenant_id: object) -> Iterator[Session]:
        with self._runtime.snapshot_session(tenant_id) as db:
            assert isinstance(tenant_id, UUID)
            self._prepare(db, tenant_id)
            if db.scalar(select(func.app_current_tenant_id())) != tenant_id:
                raise WrongOrganisation("the prepared session is not this run's")
            yield db

    def platform_session(self) -> AbstractContextManager[Session]:
        return self._runtime.platform_session()


@dataclass
class _Boundary:
    finishing: bool = False
    crossed: bool = False
    leaving: bool = False

    def watch(self, db: Session) -> None:
        def before_commit(session: Session) -> None:
            # A savepoint inside the handler's work is its own business.
            if not self.finishing and not session.in_nested_transaction():
                self.crossed = True
                raise HandlerCommitted("a task handler must not commit")

        def after_rollback(session: Session, previous: object) -> None:
            # A write that fails is rolled back by SQLAlchemy itself, and leaves
            # the session inactive: a database fault, not the handler's doing.
            own = self.finishing or self.leaving or not session.is_active
            if not own and not getattr(previous, "nested", False):
                self.crossed = True

        def after_end(session: Session, transaction: SessionTransaction) -> None:
            # Also ``db.close()``, which rolls back without saying so. A write
            # that failed leaves the outer transaction in place.
            if transaction.parent is None and not (self.finishing or self.leaving):
                self.crossed = True

        event.listen(db, "before_commit", before_commit)
        event.listen(db, "after_transaction_end", after_end)
        event.listen(db, "after_soft_rollback", after_rollback)


def _task_handler(module_code: str, declared: TaskSpec) -> Callable[..., object]:
    handler = resolve_task_handler(declared)
    return owing_call(module_code, handler) if declared.even_off else handler


def _raise_interrupted(signum: int, frame: FrameType | None) -> None:
    raise ChildInterrupted()


@contextmanager
def _interruptible(enabled: bool) -> Iterator[None]:
    """A stop request reaches the handler only: not the finishing after it."""
    if not enabled:
        yield
        return
    signal.signal(signal.SIGUSR1, _raise_interrupted)
    try:
        yield
    finally:
        signal.signal(signal.SIGUSR1, signal.SIG_IGN)


@contextmanager
def _database_faults() -> Iterator[list[DBAPIError]]:
    """The database errors raised while one run has this process."""
    faults: list[DBAPIError] = []

    def remember(context: ExceptionContext) -> None:
        if isinstance(context.sqlalchemy_exception, DBAPIError):
            faults.append(context.sqlalchemy_exception)

    event.listen(Engine, "handle_error", remember)
    try:
        yield faults
    finally:
        event.remove(Engine, "handle_error", remember)


def _changed_under(faults: list[DBAPIError]) -> DBAPIError | None:
    """The serialization failure among a run's database faults, if any."""
    return next(
        (f for f in faults if getattr(f.orig, "sqlstate", None) == "40001"), None
    )


class _OwnSessions:
    """``TaskSessions`` for one run."""

    def __init__(
        self,
        runtime: TenantSessions,
        *,
        tenant_id: UUID,
        run_id: UUID,
        token: UUID,
        idle_seconds: int,
    ) -> None:
        self._runtime = runtime
        self._tenant_id = tenant_id
        self._run_id = run_id
        self._token = token
        self._idle_ms = str(idle_seconds * 1000)
        self._open = False
        self.lost = False
        self.crossed = False

    @contextmanager
    def transaction(self) -> Iterator[Session]:
        if self._open:
            raise RuntimeError("a transaction of this run is already open")
        self._open = True
        boundary = _Boundary()
        opened: Session | None = None
        try:
            with open_session(self._runtime, self._tenant_id) as db:
                opened = db
                boundary.watch(db)
                try:
                    db.execute(
                        text(
                            "SELECT set_config("
                            "'idle_in_transaction_session_timeout', :ms, true)"
                        ),
                        {"ms": self._idle_ms},
                    )
                    # Held until this block commits: a run that is recovered or
                    # taken away can write nothing afterwards. A key share lock,
                    # so that ``renew_runs`` still renews the lease meanwhile.
                    Runs = plane_of(self._tenant_id).runs
                    held = db.scalar(
                        select(Runs.id)
                        .where(
                            Runs.tenant_id == self._tenant_id,
                            Runs.id == self._run_id,
                            Runs.status == RUNNING,
                            Runs.run_token == self._token,
                        )
                        .with_for_update(read=True, key_share=True)
                    )
                    if held is None:
                        self.lost = True
                        raise _Refused()
                    yield db
                    if boundary.crossed:
                        raise HandlerCommitted(
                            "a task handler must not commit or roll back"
                        )
                    boundary.finishing = True
                except BaseException:
                    boundary.leaving = True
                    raise
        finally:
            self.crossed = self.crossed or boundary.crossed
            self._open = False
            if opened is not None:
                event.listen(opened, "after_begin", _closed)


class Progress:
    """What one run reports: handed on at most every ``every`` seconds; the
    latest value not handed on goes with the outcome."""

    def __init__(
        self,
        send: Callable[[int, int], None],
        every: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._send = send
        self._every = every
        self._clock = clock
        self._lock = threading.Lock()
        self._next = 0.0
        self._closed = False
        self.latest: tuple[int, int] | None = None
        self.unsent = False

    def __call__(self, done: int, total: int) -> None:
        if not all(type(v) is int and 0 <= v <= _PROGRESS_MAX for v in (done, total)):
            logger.warning("progress must be two numbers from 0; ignored")
            return
        with self._lock:
            if self._closed:
                return
            self.latest, self.unsent = (done, total), True
            now = self._clock()
            if now < self._next:
                return
            self._next = now + self._every
            # A stop request must not cut a message in half.
            before = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGUSR1})
            try:
                self._send(done, total)
                self.unsent = False
            except Exception as exc:
                logger.warning("progress not sent (%s)", type(exc).__name__)
            finally:
                signal.pthread_sigmask(signal.SIG_SETMASK, before)

    def close(self) -> None:
        """The run has ended: a thread its handler left behind reports no more,
        neither to a parent that expects nothing nor for the next run."""
        with self._lock:
            self._closed = True


def _closed(session: Session, transaction: object, connection: object) -> None:
    raise RuntimeError("this transaction block has ended; open another")


@contextmanager
def _requester(
    runtime: TenantSessions,
    tenant_id: UUID,
    run_id: UUID,
    kind: str,
    module_code: str,
    code: str,
) -> Iterator[None]:
    """Say who asked, from the run's own row, for a task that acts for them."""
    declared = (
        None if kind == "job" else active_outbox_event_types().task(module_code, code)
    )
    if declared is None or declared.acts_for != "requester" or tenant_id == PLATFORM:
        yield
        return
    Runs = plane_of(tenant_id).runs
    with open_session(runtime, tenant_id) as db:
        asked = db.execute(
            select(Runs.requested_by, Runs.requested_audience).where(
                Runs.tenant_id == tenant_id, Runs.id == run_id
            )
        ).one()
    with run_requester(asked.requested_by, asked.requested_audience):
        yield


@contextmanager
def _origin(
    runtime: TenantSessions, tenant_id: UUID, run_id: UUID, kind: str
) -> Iterator[None]:
    """A task a load queued runs as part of that load."""
    if kind != "task" or tenant_id == PLATFORM:
        yield
        return
    Runs = plane_of(tenant_id).runs
    with open_session(runtime, tenant_id) as db:
        marked = db.scalar(
            select(Runs.from_a_file).where(
                Runs.tenant_id == tenant_id, Runs.id == run_id
            )
        )
    with loading_a_file(marked is True):
        yield


def _saving_notes(run: Callable[..., dict[str, object]]) -> Callable[..., Any]:
    """The steps the run could not take for something missing, saved after it in
    a save of its own: the run's own save was undone with them. A note never
    changes how the run ended."""

    @wraps(run)
    def noted(runtime: TenantSessions, *args: Any, **kwargs: Any) -> Any:
        with noting() as notes:
            try:
                return run(runtime, *args, **kwargs)
            finally:
                if notes:
                    tenant_id = kwargs["tenant_id"]
                    try:
                        with open_session(runtime, tenant_id) as db:
                            save_notes(db, tenant_id, notes)
                    except Exception:
                        logger.warning("missing notes not saved", exc_info=True)

    return noted


@_saving_notes
def execute(
    runtime: TenantSessions,
    catalogue: JobCatalogue,
    *,
    tenant_id: UUID,
    run_id: UUID,
    token: UUID,
    attempt: int,
    kind: str,
    task: str,
    args: dict[str, object],
    policy: RunPolicy = RunPolicy(),
    interruptible: bool = False,
    idle_seconds: int = 30,
    progress: Progress | None = None,
    retention: Retention = Retention(),
) -> dict[str, object]:
    """Run one started run and say how it ended. Every outcome but
    ``succeeded`` leaves nothing of the handler's work behind."""
    module_code, _, code = task.partition(":")
    boundary = _Boundary()
    spec: TaskSpec | JobRunSpec | None = None
    own: _OwnSessions | None = None
    called: tuple[JobOutcome | None] | None = None
    try:
        # The run is the audit actor; the name holds until every commit.
        with (
            claimed_run(kind, f"{module_code}.{code}"),
            job_run(f"{module_code}.{code}"),
            _requester(runtime, tenant_id, run_id, kind, module_code, code),
            _origin(runtime, tenant_id, run_id, kind),
            _database_faults() as faults,
        ):
            declared = (
                None
                if kind == "job"
                else active_outbox_event_types().task(module_code, code)
            )
            context = TaskRunContext(
                tenant_id=tenant_id,
                run_id=run_id,
                task=task,
                attempt=attempt,
                idempotency_key=f"{tenant_id}:{run_id}",
                report=progress,
            )
            result: object = None
            job = catalogue.get(module_code, code) if kind == "job" else None
            if job is not None and (job.spec.plane == ModulePlane.PLATFORM) != (
                tenant_id == PLATFORM
            ):
                job = None
            # Known before a session is opened, so that a fault there is judged
            # by it too.
            spec = declared if job is None else JobRunSpec.of(job.spec)
            own_job = job is not None and job.spec.mode == "own_session"
            if own_job or (declared is not None and declared.mode == "own_session"):
                own = _OwnSessions(
                    runtime,
                    tenant_id=tenant_id,
                    run_id=run_id,
                    token=token,
                    idle_seconds=idle_seconds,
                )
                if job is None:
                    assert declared is not None
                    handler = _task_handler(module_code, declared)
                    model = declared.args_model.model_validate(args)
                    with _interruptible(interruptible):
                        result = handler(own, model, context)
                else:
                    with _interruptible(interruptible):
                        called = (
                            call_own_session_job(
                                own,
                                catalogue=catalogue,
                                entry=job,
                                tenant_id=tenant_id,
                                args=args,
                                attempt=attempt,
                                retention=retention,
                            ),
                        )
                if own.lost:
                    raise _Refused()
                if own.crossed:
                    raise HandlerCommitted(
                        "a task handler must not commit or roll back"
                    )
            snapshot = job is not None and job.spec.snapshot
            if job is not None and snapshot:
                with open_session(runtime, tenant_id) as db:
                    if not lengthen_lease(
                        db,
                        tenant_id=tenant_id,
                        run_id=run_id,
                        token=token,
                        seconds=JobRunSpec.of(job.spec).hard_limit_seconds
                        + policy.lease_seconds,
                    ):
                        raise _Refused()
            with (
                runtime.snapshot_session(tenant_id)
                if snapshot
                else open_session(runtime, tenant_id)
            ) as db:
                boundary.watch(db)
                try:
                    if snapshot:
                        assert spec is not None
                        if not lock_run(
                            db,
                            tenant_id=tenant_id,
                            run_id=run_id,
                            token=token,
                            idle_seconds=spec.hard_limit_seconds,
                        ):
                            raise _Refused()
                        level = db.connection().get_isolation_level()
                        if level != "REPEATABLE READ":
                            raise RuntimeError(f"a snapshot job ran at {level}")
                    if kind == "job":
                        if job is None:
                            raise LookupError(
                                "job is not declared by any enabled module"
                            )
                        with _interruptible(interruptible):
                            run_job(
                                db,
                                catalogue=catalogue,
                                entry=job,
                                tenant_id=tenant_id,
                                args=args,
                                attempt=attempt,
                                called=called,
                                retention=retention,
                            )
                    elif own is not None:
                        pass
                    else:
                        if declared is None:
                            raise LookupError(
                                "task is not declared by any installed module"
                            )
                        handler = _task_handler(module_code, declared)
                        model = declared.args_model.model_validate(args)
                        with _interruptible(interruptible):
                            result = handler(db, model, context)
                    if snapshot and (changed := _changed_under(faults)):
                        # Caught by the handler or in a savepoint: the rest
                        # would be half a result.
                        raise changed
                    if boundary.crossed:
                        raise HandlerCommitted(
                            "a task handler must not commit or roll back"
                        )
                    if not finish_run(
                        db,
                        tenant_id=tenant_id,
                        run_id=run_id,
                        token=token,
                        result=result,
                        progress=None if progress is None else progress.latest,
                        policy=policy,
                    ):
                        raise _Refused()
                    boundary.finishing = True
                except BaseException:
                    # The rollback that follows is the session's, not the
                    # handler's.
                    boundary.leaving = True
                    raise
    except _Refused:
        return {"outcome": REFUSED}
    except ChildInterrupted:
        return {"outcome": INTERRUPTED}
    except RetryAt as exc:
        if boundary.crossed or (own is not None and own.crossed):
            return {
                "outcome": FAILED,
                "error_type": HandlerCommitted.__name__,
                "retryable": False,
            }
        if isinstance(exc.when, datetime):
            return {"outcome": POSTPONED, "at": exc.when.isoformat()}
        return {"outcome": POSTPONED, "after": exc.when.total_seconds()}
    except OutcomeUnknown:
        logger.warning("run %s of %s does not know its outcome", run_id, task)
        return {
            "outcome": FAILED,
            "error_type": OUTCOME_UNKNOWN,
            "retryable": False,
            "unknown": True,
        }
    except Exception as exc:
        if boundary.finishing:
            raise CommitFailed(type(exc).__name__) from exc
        cause: Exception = exc
        # A handler that swallowed a database fault and went on sees only that
        # its session is unusable: judge the run by the fault.
        if isinstance(exc, InvalidRequestError) and spec is not None:
            cause = next((f for f in faults if is_retryable(spec, f)), exc)
        # The class only: a message can carry customer data.
        logger.warning("run %s of %s failed: %s", run_id, task, type(cause).__name__)
        return {
            "outcome": FAILED,
            "error_type": type(cause).__name__,
            "retryable": spec is not None
            and not boundary.crossed
            and not (own is not None and own.crossed)
            and is_retryable(spec, cause),
        }
    return {"outcome": SUCCEEDED}


def _child_url(database_url: str) -> str:
    url = make_url(database_url)
    query = dict(url.query)
    for key, value in _CONNECTION_OPTIONS.items():
        query.setdefault(key, value)
    options = query.get("options", "")
    query["options"] = f"{options} {_CHECK_CONNECTION}".strip()
    return url.set(query=query).render_as_string(hide_password=False)


def child_runtime(
    database_url: str,
    platform_database_url: str | None = None,
    legacy_tenant_settings: tuple[str, ...] = (),
) -> DatabaseRuntime:
    """No pool, so nothing passes between runs and an idle child holds no
    connection; and a killed child's statement is noticed within seconds."""
    return DatabaseRuntime.from_urls(
        database_url=_child_url(database_url),
        platform_database_url=None
        if platform_database_url is None
        else _child_url(platform_database_url),
        hide_parameters=True,
        pooled=False,
        legacy_tenant_settings=legacy_tenant_settings,
    )


def load(header: dict[str, object]) -> tuple[TenantSessions, JobCatalogue]:
    """Everything a handler may rely on, as the web process installs it."""
    from dotmac_kernel.app_factory import create_app
    from dotmac_kernel.assembly import ProductAssemblySpec
    from dotmac_kernel.module_choice import for_worker
    from dotmac_kernel.source_applications import (
        SourceApplicationRegistry,
        active_source_applications,
        install_host_application,
        install_source_applications,
    )

    from dotmac_durable_timers.execution import install_job_specs
    from dotmac_durable_timers.organisations import (
        legacy_tenant_settings,
        session_preparer,
    )
    from dotmac_durable_timers.run import install_app_keys, load_assembly

    spec = load_assembly(str(header["assembly"]))
    if not isinstance(spec, ProductAssemblySpec):
        raise TypeError("the assembly must be a ProductAssemblySpec")
    # A switched-off module's handlers and tasks are not loaded here either.
    spec = for_worker(spec, wait=False)
    registry = create_app(spec).state.module_registry
    # The runner's name for this application is accepted, as ``create_app`` does
    # for a configured host.
    host = str(header["source_application"])
    accepted = active_source_applications().codes() | {host}
    install_source_applications(SourceApplicationRegistry(accepted))
    install_host_application(host)
    catalogue = JobCatalogue.from_registry(
        registry, set(spec.disabled_modules), module_planes=spec.module_planes
    )
    install_job_specs({entry.key: entry.spec for entry in catalogue.entries()})
    platform = header.get("platform_database_url")
    runtime = child_runtime(
        str(header["database_url"]),
        None if platform is None else str(platform),
        legacy_tenant_settings(spec.providers),
    )
    # A task process opens what its task needs, so it loads the keys itself.
    with runtime.session_factory() as key_db:
        install_app_keys(spec, key_db)
    prepare = session_preparer(spec.providers)
    if prepare is None:
        return runtime, catalogue
    return PreparedSessions(runtime, prepare), catalogue


def serve(
    channel: Channel,
    *,
    loader: Callable[[dict[str, object]], tuple[TenantSessions, JobCatalogue]] = load,
) -> None:
    signal.signal(signal.SIGUSR1, signal.SIG_IGN)
    logging.basicConfig(level=logging.INFO)
    header, _ = channel.receive(max_body=MAX_MESSAGE)
    runtime, catalogue = loader(header)
    channel.send({"op": "ready"})
    while True:
        header, body = channel.receive(max_body=MAX_MESSAGE)
        message = json.loads(body)
        progress = Progress(
            lambda done, total: channel.send(
                {"op": "progress", "done": done, "total": total},
                timeout=_SEND_SECONDS,
            ),
            message["progress_seconds"],
        )
        try:
            outcome = execute(
                runtime,
                catalogue,
                tenant_id=UUID(message["tenant_id"]),
                run_id=UUID(message["run_id"]),
                token=UUID(message["token"]),
                attempt=message["attempt"],
                kind=message["kind"],
                task=message["task"],
                args=message["args"],
                policy=RunPolicy(lane_priority=message["priorities"]),
                interruptible=True,
                idle_seconds=message["idle_seconds"],
                retention=Retention(**message["retention"]),
                progress=progress,
            )
        except CommitFailed as exc:
            logger.error("commit failed (%s); ending this process", exc)
            raise SystemExit(EXIT_COMMIT_FAILED) from None
        progress.close()
        if progress.unsent:
            outcome["progress"] = progress.latest
        channel.send({"op": "done", **outcome})


__all__ = [
    "EXIT_COMMIT_FAILED",
    "FAILED",
    "INTERRUPTED",
    "POSTPONED",
    "REFUSED",
    "SUCCEEDED",
    "CommitFailed",
    "HandlerCommitted",
    "PreparedSessions",
    "Progress",
    "child_runtime",
    "execute",
    "load",
    "serve",
]
