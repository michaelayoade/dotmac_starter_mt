"""Progress, the owner's cancel and the run page, without a database."""

from __future__ import annotations

import json
import signal
import threading
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import dotmac_durable_timers
import dotmac_ui
import pytest
from dotmac_durable_timers import supervisor, tasks, web, worker
from dotmac_durable_timers.limits import Retention, RunnerSettings, SettingsError
from dotmac_durable_timers.supervisor import Supervisor
from dotmac_kernel.exceptions import ConflictError
from fastapi import HTTPException
from jinja2 import Environment, FileSystemLoader


def _context(**extra: object) -> tasks.TaskRunContext:
    return tasks.TaskRunContext(uuid.uuid4(), uuid.uuid4(), "m:t", 1, "k", **extra)  # type: ignore[arg-type]


def test_progress_without_a_runner_does_nothing() -> None:
    _context().progress(1, 2)


def test_progress_is_handed_on_at_most_every_interval() -> None:
    sent: list[tuple[int, int]] = []
    now = [100.0]
    progress = worker.Progress(
        lambda done, total: sent.append((done, total)), 5.0, clock=lambda: now[0]
    )
    context = _context(report=progress)
    context.progress(1, 10)
    context.progress(2, 10)
    assert sent == [(1, 10)]
    assert (progress.latest, progress.unsent) == ((2, 10), True)
    now[0] += 5.0
    context.progress(3, 10)
    assert sent == [(1, 10), (3, 10)] and not progress.unsent


def test_a_progress_that_cannot_be_sent_never_reaches_the_handler() -> None:
    def broken(done: int, total: int) -> None:
        raise OSError("gone")

    progress = worker.Progress(broken, 5.0)
    _context(report=progress).progress(1, 2)
    assert progress.unsent
    # The stop request is let through again.
    assert signal.SIGUSR1 not in signal.pthread_sigmask(signal.SIG_BLOCK, set())


def test_a_thread_left_behind_reports_nothing_after_the_run() -> None:
    sent: list[tuple[int, int]] = []
    progress = worker.Progress(lambda *v: sent.append(v), 0.001)
    context = _context(report=progress)
    context.progress(1, 3)
    progress.close()
    left = threading.Thread(target=context.progress, args=(2, 3))
    left.start()
    left.join()
    assert sent == [(1, 3)]
    assert (progress.latest, progress.unsent) == ((1, 3), False)


@pytest.mark.parametrize("bad", [(-1, 2), (1, 2**31), (1.5, 2), ("1", 2), (True, 2)])
def test_values_that_cannot_be_stored_are_dropped(bad: tuple) -> None:
    sent: list[object] = []
    progress = worker.Progress(lambda *v: sent.append(v), 5.0)
    progress(*bad)
    assert sent == [] and progress.latest is None


def test_the_progress_interval_is_a_positive_setting() -> None:
    assert RunnerSettings(progress_seconds=0.5).progress_seconds == 0.5
    with pytest.raises(SettingsError):
        RunnerSettings(progress_seconds=0)


def test_a_failed_progress_write_stays_in_the_runner(
    caplog: pytest.LogCaptureFixture,
) -> None:
    tried: list[object] = []

    class Down:
        @contextmanager
        def tenant_session(self, tenant_id: object):
            tried.append(tenant_id)
            raise OSError("the database is away")
            yield

    tenant = uuid.uuid4()
    run = SimpleNamespace(
        tenant_id=tenant,
        started=SimpleNamespace(run_id=uuid.uuid4(), token=uuid.uuid4()),
    )
    clock = [100.0]
    runner = SimpleNamespace(
        _runtime=Down(),
        _now=lambda: clock[0],
        _next_progress=0.0,
        settings=RunnerSettings(progress_seconds=5.0),
    )
    Supervisor._progress(runner, run, 1, 2)  # type: ignore[arg-type]
    assert tried == [tenant]
    assert "could not record progress" in caplog.text
    # With the database away the runner does not wait for it once per child.
    Supervisor._progress(runner, run, 2, 2)  # type: ignore[arg-type]
    assert tried == [tenant]
    clock[0] += 5.0
    Supervisor._progress(runner, run, 2, 2)  # type: ignore[arg-type]
    assert tried == [tenant, tenant]
    # The last value of a run is not dropped for another run's fault.
    Supervisor._progress(runner, run, 2, 2, final=True)  # type: ignore[arg-type]
    assert tried == [tenant, tenant, tenant]


@pytest.mark.parametrize(("took", "waits"), [(0.4, False), (0.6, True)])
def test_after_a_slow_progress_write_the_next_waits(
    monkeypatch: pytest.MonkeyPatch, took: float, waits: bool
) -> None:
    clock, written = [100.0], []

    def write(db: object, **values: object) -> None:
        written.append(values["done"])
        clock[0] += took

    @contextmanager
    def session(runtime: object, tenant_id: object):
        yield None

    monkeypatch.setattr(supervisor, "record_progress", write)
    monkeypatch.setattr(supervisor, "open_session", session)
    runner = SimpleNamespace(
        _runtime=None,
        _now=lambda: clock[0],
        _next_progress=0.0,
        settings=RunnerSettings(progress_seconds=5.0),
    )
    run = SimpleNamespace(
        tenant_id=uuid.uuid4(),
        started=SimpleNamespace(run_id=uuid.uuid4(), token=uuid.uuid4()),
    )
    Supervisor._progress(runner, run, 1, 3)  # type: ignore[arg-type]
    Supervisor._progress(runner, run, 2, 3)  # type: ignore[arg-type]
    assert written == ([1] if waits else [1, 2])


def test_a_progress_message_never_waits_long_for_the_parent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[tuple[object, float | None]] = []
    message = {"progress_seconds": 5.0, "lane": "default", "priorities": {}}
    fields = ("tenant_id", "run_id", "token", "correlation_id")
    message.update({name: str(uuid.uuid4()) for name in fields})
    message.update(
        kind="task", task="m:t", module_code="m", code="t", args={}, attempt=1
    )
    message["idle_seconds"] = 30
    message["retention"] = {}
    inbox = [({}, b""), ({}, json.dumps(message).encode())]

    class Channel:
        def receive(self, *, max_body: int):
            if not inbox:
                raise SystemExit(0)
            return inbox.pop(0)

        def send(self, header, body=b"", timeout: float | None = None) -> None:
            sent.append((header["op"], timeout))

    def execute(*args: object, progress: worker.Progress, **values: object) -> dict:
        progress(1, 2)
        return {"outcome": "succeeded"}

    monkeypatch.setattr(worker, "execute", execute)
    monkeypatch.setattr(signal, "signal", lambda *a: None)
    with pytest.raises(SystemExit):
        worker.serve(Channel(), loader=lambda header: (None, None))  # type: ignore[arg-type,return-value]
    assert sent[1][0] == "progress"
    assert sent[1][1] is not None and sent[1][1] <= 0.1
    assert sent[2][0] == "done"


def _run(**extra: object) -> SimpleNamespace:
    values: dict[str, object] = {
        "id": uuid.uuid4(),
        "task": "m:t",
        "status": "running",
        "note": None,
        "queued_at": datetime(2026, 1, 1, tzinfo=UTC),
        "attempt": 1,
        "last_error_type": None,
        "progress_done": None,
        "progress_total": None,
    }
    values.update(extra)
    return SimpleNamespace(**values)


def _page(run: SimpleNamespace, owner_cancelled: set[uuid.UUID]) -> str:
    env = Environment(
        loader=FileSystemLoader(
            [
                str(Path(dotmac_durable_timers.__file__).parent / "templates"),
                str(Path(dotmac_ui.__file__).parent / "templates"),
            ]
        ),
        autoescape=True,
    )
    env.filters["local_datetime"] = str
    env.globals.update(
        surface_url=lambda route, **values: f"/{route}/{values['run_id']}",
        status_of=lambda vocabulary, status: SimpleNamespace(label=status, tone="info"),
        csrf_token="t",
    )
    return env.get_template("admin/durable_timers/_runs.html").render(
        tabs=[],
        view="all",
        label="Jobs",
        runs=[run],
        active_statuses=tasks.ACTIVE_STATUSES,
        owner_cancelled=owner_cancelled,
        older=None,
    )


def test_the_run_page_shows_progress() -> None:
    assert "3 / 8" in _page(_run(progress_done=3, progress_total=8), set())
    assert " / " not in _page(_run(), set()).split("<tbody")[1].split("<form")[0]


def test_the_run_page_offers_no_cancel_for_an_owner_cancelled_run() -> None:
    run = _run()
    assert f"/cancel/{run.id}" in _page(run, set())
    assert f"/cancel/{run.id}" not in _page(run, {run.id})


def test_the_run_page_asks_the_declaration_who_may_cancel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mine, free, job = (
        _run(id=uuid.uuid4(), kind=kind, task=task)
        for kind, task in (("task", "m:owned"), ("task", "m:free"), ("job", "m:owned"))
    )
    specs = {"owned": "owner", "free": "run"}
    vocabulary = SimpleNamespace(
        task=lambda module, code: SimpleNamespace(cancel=specs[code])
    )
    shown: dict[str, object] = {}
    monkeypatch.setattr(tasks, "active_outbox_event_types", lambda: vocabulary)
    monkeypatch.setattr(tasks, "list_runs", lambda *a, **k: (mine, free, job))
    monkeypatch.setattr(web, "_tabs", lambda *a: [])
    monkeypatch.setattr(
        web, "render", lambda request, name, values: shown.update(values)
    )
    router = web._pages(web._staff)
    route = next(r for r in router.routes if r.name == "runs")  # type: ignore[attr-defined]
    who = SimpleNamespace(
        db=None,
        tenant_id=uuid.uuid4(),
        pages="",
        catalogue=SimpleNamespace(on=lambda *, platform: []),
    )
    route.endpoint(request=None, view="all", before=None, who=who)  # type: ignore[attr-defined]
    assert shown["owner_cancelled"] == {mine.id}


@pytest.mark.parametrize("granted", [set(), {"durable_timers.jobs.read"}, None])
def test_cancel_needs_manage_and_an_owner_task_is_refused_to_its_holder(
    monkeypatch: pytest.MonkeyPatch, granted: set[str] | None
) -> None:
    """``None`` grants manage."""
    granted = {"durable_timers.jobs.manage"} if granted is None else granted
    asked: list[str] = []

    def require(permission: str):
        def guard():
            asked.append(permission)
            if permission not in granted:
                raise HTTPException(403)
            return SimpleNamespace(id=uuid.uuid4())

        return guard

    def refuses(db: object, **values: object) -> str:
        raise tasks.TaskError("only the module that owns this task can cancel it")

    monkeypatch.setattr(web, "require_web_permission", require)
    monkeypatch.setattr(tasks, "cancel_run", refuses)
    router = web._pages(web._staff)
    route = next(r for r in router.routes if r.name == "cancel")  # type: ignore[attr-defined]
    caller = route.dependant.dependencies[-1].call  # type: ignore[attr-defined]
    party = {d.name: d.call for d in route.dependant.dependencies[-1].dependencies}[
        "party"
    ]
    if "durable_timers.jobs.manage" not in granted:
        with pytest.raises(HTTPException):
            party()
    else:
        who = caller(
            db=None,
            tenant=SimpleNamespace(id=uuid.uuid4()),
            catalogue=None,
            party=party(),
        )
        with pytest.raises(ConflictError):
            route.endpoint(request=None, run_id=uuid.uuid4(), who=who)  # type: ignore[attr-defined]
    assert asked == ["durable_timers.jobs.manage"]


@pytest.mark.parametrize(
    "field",
    [
        "sent_events_seconds",
        "ended_runs_seconds",
        "timer_history_seconds",
        "purge_seconds",
    ],
)
def test_retention_must_be_positive(field: str) -> None:
    with pytest.raises(SettingsError):
        Retention(**{field: 0})
