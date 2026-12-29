"""An assembly and handlers for the runner's process tests. Imported by the
parent and, again, by each child process."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from dotmac_durable_timers import worker
from dotmac_durable_timers.health import LoggingHealthSink
from dotmac_durable_timers.jobs import JobOutcome
from dotmac_durable_timers.manifest import module as timers_module
from dotmac_durable_timers.tasks import (
    OutcomeUnknown,
    RetryAt,
    TaskRunContext,
    TaskSessions,
    enqueue_task,
)
from dotmac_kernel.api_documentation import api_documentation_policy
from dotmac_kernel.assembly import ProductAssemblySpec
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.child_process import Channel
from dotmac_kernel.jobs import Backoff, JobSpec, RunFailed, TaskSpec
from dotmac_kernel.messaging.models import OutboxEvent
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.planes import ModulePlane, ModulePlaneSelection
from dotmac_kernel.surface_selection import SELECT_ALL
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError, OperationalError
from sqlalchemy.orm import Session

EFFECT_ACTION = "durable_timers.job.run_now"


class Args(BaseModel):
    device: str = "d"
    do: str = "ok"
    seconds: float = 30.0


def effect(db: Session, tenant_id: object, what: str) -> None:
    write_audit_event(
        db,
        tenant_id=tenant_id,  # type: ignore[arg-type]
        actor_type="system",
        actor_id="tests",
        action=EFFECT_ACTION,
        entity_type="effect",
        entity_id=what,
    )


def _asked(context: TaskRunContext) -> bool:
    """Whether this run has asked for later before, across processes."""
    flag = f"/tmp/task-later-{context.run_id}"  # noqa: S108
    try:
        os.close(os.open(flag, os.O_CREAT | os.O_EXCL))
    except FileExistsError:
        os.unlink(flag)
        return True
    return False


def _row(context: TaskRunContext) -> OutboxEvent:
    """A row to write with the ORM; its number is the run's, so it is taken once."""
    return OutboxEvent(
        id=context.run_id,
        tenant_id=context.tenant_id,
        event_type="contract.activated",
        payload={},
        status="pending",
    )


def _write(db: Session, args: Args, context: TaskRunContext) -> None:
    """An ORM write that fails: SQLAlchemy then rolls back by itself."""
    if args.do == "write-duplicate":
        db.add(_row(context))
        db.flush()
        db.expunge_all()
        try:
            with db.begin_nested():
                db.add(_row(context))
                db.flush()
        except IntegrityError:
            return
        raise AssertionError("the second row was accepted")
    if context.attempt > 1:
        return
    pid = db.execute(text("SELECT pg_backend_pid()")).scalar_one()
    with db.get_bind().connect() as other:  # type: ignore[union-attr]
        other.execute(text("SELECT pg_terminate_backend(:pid)"), {"pid": pid})
    db.add(_row(context))
    try:
        db.flush()
    except DBAPIError:
        if args.do == "write-cut":
            raise
        if args.do == "write-cut-rollback":
            db.rollback()  # what no handler may do


def _step(db: Session, parts: list[str], context: TaskRunContext) -> None:
    """One part of a chain: queue the next in this part's own transaction."""
    this, rest = parts[0], parts[1:]
    if rest:
        enqueue_task(
            db,
            tenant_id=context.tenant_id,
            task="tests_tasks:free",
            args={"do": "step:" + ",".join(rest)},
        )
    if this == "bad":
        raise ValueError("this part fails")


def run(db: Session, args: Args, context: TaskRunContext) -> object:
    effect(db, context.tenant_id, str(context.run_id))
    db.flush()
    if args.do.startswith("step:"):
        _step(db, args.do.removeprefix("step:").split(","), context)
    if args.do == "flaky" and context.attempt == 1:
        raise ValueError("fails once")
    if args.do == "ok":
        return {"pid": os.getpid()}
    if args.do == "sleep":
        time.sleep(args.seconds)
    elif args.do.startswith("write-"):
        _write(db, args, context)
    elif args.do == "die":
        os.kill(os.getpid(), 9)
    elif args.do == "swallow":
        for _ in range(int(args.seconds * 10)):
            try:
                time.sleep(0.1)
            except Exception:  # noqa: S110 - the point of the test
                pass
    elif args.do == "cut" and context.attempt == 1:
        # The connection is lost, the handler swallows that and goes on.
        for statement in (
            "SELECT pg_terminate_backend(pg_backend_pid())",
            "SELECT 1",
        ):
            try:
                db.execute(text(statement))
            except Exception:
                if statement == "SELECT 1":
                    raise
    elif args.do == "helper":
        helper = subprocess.Popen(  # noqa: S603
            [sys.executable, "-c", "import time; time.sleep(60)"]
        )
        with open(f"/tmp/task-helper-{context.run_id}", "w") as handle:  # noqa: S108
            handle.write(str(helper.pid))
        # Deaf to the request to stop: only the kill ends it.
        while True:
            try:
                time.sleep(1)
            except BaseException:  # noqa: S110
                pass
    elif args.do == "commit":
        db.commit()
    elif args.do == "close":
        db.close()
    elif args.do == "commit-and-swallow":
        try:
            db.commit()
        except Exception:  # noqa: S110
            pass
    elif args.do == "memory":
        hog = bytearray(600 * 1024 * 1024)
        hog[::4096] = b"x" * len(hog[::4096])
        time.sleep(args.seconds)
    elif args.do == "environment":
        return {"names": sorted(k for k in os.environ if "DISPATCHER" in k.upper())}
    elif args.do == "later":
        if not _asked(context):
            raise RetryAt(timedelta(seconds=args.seconds))
    elif args.do == "later-never":
        raise RetryAt(timedelta.max)
    elif args.do == "later-at-never":
        raise RetryAt(datetime.max.replace(tzinfo=UTC))
    elif args.do == "later-always":
        raise RetryAt(timedelta(0))
    elif args.do == "progress":
        context.progress(1, 4)
        context.progress(3, 4)
        time.sleep(args.seconds)
    elif args.do == "progress-and-fail":
        context.progress(1, 4)
        context.progress(3, 4)
        raise RuntimeError("secret-looking detail")
    elif args.do == "fail":
        raise RuntimeError("secret-looking detail")
    elif args.do == "rows":
        rows(db, context)
    elif args.do == "own":
        own(db, context.tenant_id)
    return None


def talk(sessions: TaskSessions, args: Args, context: TaskRunContext) -> object:
    """Read, talk, write."""
    with sessions.transaction() as db:
        effect(db, context.tenant_id, f"read:{context.run_id}")
        backend = db.execute(text("SELECT pg_backend_pid()")).scalar_one()
    if args.do == "sleep":
        with open(f"/tmp/task-backend-{context.run_id}", "w") as handle:  # noqa: S108
            handle.write(str(backend))
        time.sleep(args.seconds)
    elif args.do == "die":
        os.kill(os.getpid(), 9)
    elif args.do == "unsure":
        raise OutcomeUnknown("no answer after sending")
    elif args.do.startswith("write-"):
        with sessions.transaction() as db:
            _write(db, args, context)
    elif args.do == "inside":
        with sessions.transaction() as db:
            db.execute(text("SELECT 1"))
            time.sleep(args.seconds)
    elif args.do == "long-block":
        with sessions.transaction() as db:
            effect(db, context.tenant_id, f"held:{context.run_id}")
            time.sleep(args.seconds)
    elif args.do == "many-blocks":
        until = time.monotonic() + args.seconds
        while time.monotonic() < until:
            with sessions.transaction() as db:
                db.execute(text("SELECT pg_sleep(0.3)"))
    elif args.do == "own":
        for _ in range(2):
            with sessions.transaction() as db:
                own(db, context.tenant_id)
    elif args.do == "rows":
        for _ in range(2):  # each transaction anew
            with sessions.transaction() as db:
                rows(db, context)
    elif args.do == "late":
        db.execute(text("SELECT 1"))
    elif args.do == "nested":
        with sessions.transaction(), sessions.transaction():
            pass
    elif args.do == "commit":
        with sessions.transaction() as db:
            db.commit()
    elif args.do == "close":
        with sessions.transaction() as db:
            effect(db, context.tenant_id, f"lost:{context.run_id}")
            db.close()
    with sessions.transaction() as db:
        effect(db, context.tenant_id, f"write:{context.run_id}")
    return {"done": True}


def ended(db: Session, args: RunFailed, context: TaskRunContext) -> None:
    effect(db, context.tenant_id, f"ended:{args.run_id}:{args.error_type}")


def job_ok(db: Session, scope: object, context) -> JobOutcome:
    effect(db, context.tenant_id, context.idempotency_key)
    if "PROBE_PREPARE" in os.environ:
        own(db, context.tenant_id)
    if "PROBE_RETENTION" in os.environ:
        kept = context.retention
        return JobOutcome(detail=f"{kept.ended_runs_seconds} {kept.purge_seconds}")
    return JobOutcome(detail="done")


def job_fails(db: Session, scope: object, context) -> JobOutcome:
    raise RuntimeError("secret-looking detail")


def _task(code: str, **extra: object) -> TaskSpec:
    extra.setdefault("safe_to_repeat", True)
    extra.setdefault("handler", "tests.task_runner_probe:run")
    extra.setdefault("args_model", Args)
    return TaskSpec(
        code=code,
        **extra,  # type: ignore[arg-type]
    )


def _job(code: str, handler: str, **extra: object) -> JobSpec:
    return JobSpec(
        code=code,
        handler=f"tests.task_runner_probe:{handler}",
        plane="tenant",
        interval_seconds=3600,
        lane="jobs",
        **extra,  # type: ignore[arg-type]
    )


JOBS = (
    _job("ok", "job_ok"),
    _job("fails", "job_fails", max_attempts=2, backoff_seconds=(0,)),
)

probe_module = ModuleManifest(
    code="tests_tasks",
    version="1.0.0",
    job_package="tests",
    jobs=JOBS,
    tasks=(
        _task("work", concurrency_key="device:{device}"),
        _task("free"),
        _task("signalled", max_attempts=1, on_failed="ended"),
        _task(
            "ended",
            args_model=RunFailed,
            handler="tests.task_runner_probe:ended",
            retry_on=(Exception,),
            cancel="owner",
        ),
        _task("once", safe_to_repeat=False, max_attempts=1),
        _task("bulk", lane="bulk", concurrency_key="device:{device}"),
        _task("urgent", lane="urgent", concurrency_key="device:{device}"),
        _task("retried", retry_on=(ValueError,), backoff=Backoff(first_seconds=1)),
        _task("brief", soft_limit_seconds=2, hard_limit_seconds=4),
        _task("talk", mode="own_session", handler="tests.task_runner_probe:talk"),
        _task(
            "send",
            mode="own_session",
            handler="tests.task_runner_probe:talk",
            safe_to_repeat=False,
            max_attempts=1,
        ),
        _task(
            "strict",
            concurrency_key="device:{device}",
            strict_key_order=True,
            retry_on=(ValueError,),
            backoff=Backoff(first_seconds=2),
        ),
    ),
)


OWN_SETTING = "app.current_organization_id"


def own(db: Session, tenant_id: object) -> None:
    """What a handler that prepares nothing itself finds on its session."""
    effect(db, tenant_id, f"own:{db.info.get('own')}")


def rows(db: Session, context: TaskRunContext) -> None:
    found = db.scalar(text("SELECT count(*) FROM public.probe_rows"))
    effect(db, context.tenant_id, f"rows:{context.run_id}:{found}")


def prepare(db: Session, tenant_id: object) -> None:
    """What an application does to a session, or gets wrong."""
    how = os.environ["PROBE_PREPARE"]
    if how == "fails":
        raise LookupError("no such organisation here")
    if how == "blip":
        flag = os.environ["PROBE_PREPARE_FLAG"]
        try:
            os.close(os.open(flag, os.O_CREAT | os.O_EXCL))
        except FileExistsError:
            return
        raise OperationalError("SELECT 1", {}, Exception("the database is away"))
    if how == "other":
        db.execute(
            text("SELECT set_config('app.current_tenant', :other, true)"),
            {"other": "00000000-0000-0000-0000-000000000001"},
        )
    db.info["own"] = tenant_id


def assembly_that_prepares() -> ProductAssemblySpec:
    return replace(assembly(), providers={"durable_timers.prepare_session": prepare})


def assembly_with_own_setting() -> ProductAssemblySpec:
    providers = {
        "durable_timers.health_sink": LoggingHealthSink(),
        "durable_timers.legacy_tenant_settings": (OWN_SETTING,),
    }
    return replace(assembly(), providers=providers)


def assembly() -> ProductAssemblySpec:
    return ProductAssemblySpec(
        name="task-runner-probe",
        api_documentation=api_documentation_policy("development"),
        web_enabled=False,
        surface_selection=SELECT_ALL,
        modules=[timers_module, probe_module],
        module_planes=(
            ModulePlaneSelection(module="durable_timers", planes=(ModulePlane.TENANT,)),
        ),
    )


def serve_and_die_after_commit(channel: Channel) -> None:
    """The worker, gone between its commit and its report."""
    send = channel.send

    def dying_send(header, body=b"", **kwargs):
        if header.get("op") == "done":
            os._exit(9)
        send(header, body, **kwargs)

    channel.send = dying_send  # type: ignore[method-assign]
    worker.serve(channel)


def serve_and_never_ready(channel: Channel) -> None:
    raise SystemExit(3)


# ── real kills ──────────────────────────────────────────────────────────────


def kill_once(point: str) -> None:
    """SIGKILL this process, the first time any process reaches ``point``."""
    if os.environ.get("PROBE_KILL_AT") != point:
        return
    try:
        os.close(os.open(os.environ["PROBE_KILL_FLAG"], os.O_CREAT | os.O_EXCL))
    except FileExistsError:
        return
    os.kill(os.getpid(), signal.SIGKILL)


def around(target: object, name: str, point: str) -> None:
    """Die before (``point:before``) or after (``point:after``) ``target.name``."""
    original = getattr(target, name)

    def wrapped(*args, **kwargs):
        kill_once(f"{point}:before")
        result = original(*args, **kwargs)
        kill_once(f"{point}:after")
        return result

    setattr(target, name, wrapped)


def serve_with_kills(channel: Channel) -> None:
    """The worker, able to die on receipt, around its finish or its report."""
    around(worker, "finish_run", "finish")
    around(worker, "execute", "execute")
    worker.serve(channel)
