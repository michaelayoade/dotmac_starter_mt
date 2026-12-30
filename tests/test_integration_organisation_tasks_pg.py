# ruff: noqa: F811 - pytest fixtures imported from the sibling modules
"""An organisation's engine as tasks, as ``app_user`` on PostgreSQL."""

from __future__ import annotations

import inspect
import os
import signal
import subprocess
import sys
import threading
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from dotmac_durable_timers import module as timers_module
from dotmac_durable_timers import worker
from dotmac_durable_timers.models import SCHEMA as TIMERS_SCHEMA
from dotmac_integration import (
    dispatch,
    engine_context,
    local,
    mapping,
    poll_schedule,
    polling,
    tasks,
)
from dotmac_integration.capability_registry import (
    _reset_capability_registry,
    install_capability_registry,
)
from dotmac_integration.conformance import (
    FAKE_CAPABILITY,
    FakePlugin,
    fake_capability_registry,
)
from dotmac_integration.discovery import ConnectorRegistry
from dotmac_integration.flows import FlowSpec
from dotmac_integration.manifest import module
from dotmac_integration.outcomes import PAUSING
from dotmac_integration.retry import Outcome, OutcomeStatus
from dotmac_integration.spi import OUTCOME_CODES, InboundEvent
from dotmac_integration.task_args import PollArgs, SendArgs
from dotmac_kernel import outbox_event_types as outbox_types_module
from dotmac_kernel.outbox_event_types import (
    OutboxEventTypeRegistry,
    install_outbox_event_types,
)
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError, OperationalError
from sqlalchemy.pool import NullPool

from tests import test_integration_isolation as isolation
from tests.test_integration_organisation_dispatch_pg import _queued
from tests.test_integration_organisation_pg import (  # noqa: F401
    _audit_wiring,
    app,
    keys,
    organisations,
)
from tests.test_integration_organisation_polling_pg import _job

_TIMERS = isolation.REPO_ROOT / (
    "packages/dotmac-durable-timers/src/dotmac_durable_timers/migrations/versions"
)
_KIND = "person"


@pytest.fixture(scope="module")
def migrated_scratch():
    """The integration module's database with the task runner's tables too."""
    before = isolation.INTEGRATION_VERSIONS
    isolation.INTEGRATION_VERSIONS = f"{before} {_TIMERS}"
    try:
        yield from inspect.unwrap(isolation.migrated_scratch)()
    finally:
        isolation.INTEGRATION_VERSIONS = before


@pytest.fixture(autouse=True)
def _wired():
    previous = outbox_types_module._active_registry
    install_outbox_event_types(
        OutboxEventTypeRegistry.from_manifests([module, timers_module])
    )
    install_capability_registry(fake_capability_registry())
    yield
    outbox_types_module._active_registry = previous
    _reset_capability_registry()


class _Pages:
    """A list: pages of (event id, payload), and what to raise instead."""

    def __init__(self, *events: str) -> None:
        self.events = events or ("e1",)
        self.calls = 0
        self.fail: BaseException | None = None
        self.more = False
        self.kill = False

    def poll(self, cursor, *, config, secrets):
        self.calls += 1
        if self.kill:
            os.kill(os.getpid(), signal.SIGKILL)
        if self.fail is not None:
            raise self.fail
        return (
            tuple(
                InboundEvent(
                    provider_event_id=f"{event}",
                    event_type="made.up",
                    payload={"id": event},
                )
                for event in self.events
            ),
            f"after-{self.calls}",
        )


class _Sessions:
    def __init__(self, app, tenant_id) -> None:
        self.app, self.tenant_id = app, tenant_id

    @contextmanager
    def transaction(self):
        with self.app(self.tenant_id) as db:
            yield db
            db.commit()


def _context(tenant_id):
    return SimpleNamespace(tenant_id=tenant_id)


#: A test's own handler for one thread.
_THREAD = threading.local()


def _flow(apply, kinds) -> FlowSpec:
    return FlowSpec(
        code="tail",
        label=LocalizedText("probe.flow.tail", "Tail"),
        connector_key="fake",
        capability_id=FAKE_CAPABILITY,
        resource="tail",
        source_application="made_up",
        apply=apply,
        record_kinds=kinds,
    )


def _use(monkeypatch, registry: ConnectorRegistry, apply=None, kinds=(_KIND,)):
    monkeypatch.setattr(tasks, "connector_registry", lambda: registry)
    flow = _flow(apply or _link, kinds)

    def flows_on(db, tenant_id):
        """Every connection's "tail" list on; which are on has its own tests."""
        ids = db.execute(
            text(
                "SELECT id FROM mod_intg.tenant_connector_installations"
                " WHERE state = 'enabled'"
            )
        ).scalars()
        chosen = getattr(_THREAD, "flow", flow)
        return {(found, FAKE_CAPABILITY, "tail"): chosen for found in ids}

    monkeypatch.setattr(local, "flows_on", flows_on)


def _link(db, record) -> None:
    mapping.link(
        db,
        tenant_id=record.tenant_id,
        installation_id=record.installation_id,
        kind=_KIND,
        own_id=f"own-{record.payload['id']}",
        other_id=str(record.payload["id"]),
    )


def _list(app, tenant_id, checkpoint_id) -> dict[str, object]:
    with app(tenant_id) as db:
        row = (
            db.execute(
                text(
                    "SELECT c.version, c.paused_as, c.paused_code,"
                    " c.last_failure_code,"
                    " extract(epoch FROM c.next_attempt_at - c.last_failure_at)"
                    "  AS wait,"
                    " (SELECT count(*) FROM mod_intg.tenant_inbox_receipts r"
                    "  WHERE r.capability_binding_id = c.capability_binding_id"
                    "  AND r.state = 'processed') AS done,"
                    " (SELECT count(*) FROM mod_intg.tenant_inbox_receipts r"
                    "  WHERE r.capability_binding_id = c.capability_binding_id)"
                    "  AS kept,"
                    " (SELECT count(*) FROM mod_intg.tenant_record_links l"
                    "  JOIN mod_intg.tenant_capability_bindings b"
                    "  ON b.installation_id = l.installation_id"
                    "  WHERE b.id = c.capability_binding_id"
                    "  AND l.ended_at IS NULL) AS links"
                    " FROM mod_intg.tenant_polling_checkpoints c WHERE c.id = :c"
                ),
                {"c": checkpoint_id},
            )
            .mappings()
            .one()
        )
    return dict(row)


def _poll(app, tenant_id, checkpoint_id) -> dict[str, object]:
    return tasks.poll(
        _Sessions(app, tenant_id),
        PollArgs(checkpoint_id=checkpoint_id),
        _context(tenant_id),
    )


def _runs(app, tenant_id, key: str) -> int:
    with app(tenant_id) as db:
        return db.scalar(
            text(
                f"SELECT count(*) FROM {TIMERS_SCHEMA}.task_runs WHERE dedupe_key = :k"
            ),
            {"k": key},
        )


def test_the_record_its_link_and_the_place_are_one_save(
    app, organisations, monkeypatch
):
    mine, other = organisations
    handler = _Pages("a", "b")
    registry, job = _job(app, mine, handler)
    _use(monkeypatch, registry)
    assert _poll(app, mine, job) == {"outcome": "read", "applied": 2, "set_aside": 0}
    state = _list(app, mine, job)
    assert (state["version"], state["kept"], state["done"], state["links"]) == (
        2,
        2,
        2,
        2,
    )
    assert _runs(app, mine, f"intg.poll:{job}") == 0
    assert _poll(app, other, job) == {"outcome": "not_run"}


def test_one_record_that_cannot_be_applied_does_not_hold_the_others(
    app, organisations, monkeypatch
):
    mine, _ = organisations
    handler = _Pages("good", "bad", "also")
    registry, job = _job(app, mine, handler)
    broken = True

    def apply(db, record):
        _link(db, record)
        if broken and record.payload["id"] == "bad":
            raise ValueError("unknown person")

    _use(monkeypatch, registry, apply)
    assert _poll(app, mine, job) == {"outcome": "read", "applied": 2, "set_aside": 1}
    state = _list(app, mine, job)
    assert (state["version"], state["done"], state["links"]) == (2, 2, 2)
    broken = False
    with app(mine) as db:
        applied = local.apply_waiting(
            db,
            tenant_id=mine,
            now=datetime.now(UTC) + timedelta(hours=1),
        )
        db.commit()
    assert applied == (1, 0)
    assert _list(app, mine, job)["links"] == 3


@pytest.mark.parametrize("point", ["asking", "applying", "linked"])
def test_a_worker_killed_at_any_point_of_a_poll_saves_nothing(
    app, organisations, migrated_scratch, monkeypatch, point
):
    mine, _ = organisations
    handler = _Pages("a", "b")
    registry, job = _job(app, mine, handler)
    handler.kill = point == "asking"

    def apply(db, record):
        if point == "applying" and record.payload["id"] == "b":
            os.kill(os.getpid(), signal.SIGKILL)
        _link(db, record)
        if point == "linked" and record.payload["id"] == "b":
            os.kill(os.getpid(), signal.SIGKILL)

    _use(monkeypatch, registry, apply)
    _killed(migrated_scratch[1], lambda own: _poll(own, mine, job))
    state = _list(app, mine, job)
    assert (state["version"], state["kept"], state["links"]) == (1, 0, 0)
    handler.kill, point = False, "nowhere"
    assert _poll(app, mine, job)["applied"] == 2


def _killed(url: str, run) -> None:
    """Run it in a child with its own connections, and see the child killed."""
    child = os.fork()
    if child == 0:
        try:
            engine = create_engine(url, poolclass=NullPool)

            @contextmanager
            def own(tenant_id):
                from sqlalchemy.orm import Session

                with Session(engine) as db:

                    def scope(session, transaction, connection) -> None:
                        connection.execute(
                            text("SELECT set_config('app.current_tenant', :t, true)"),
                            {"t": str(tenant_id)},
                        )

                    from sqlalchemy import event

                    event.listen(db, "after_begin", scope)
                    yield db

            run(own)
        finally:
            os._exit(3)
    _, status = os.waitpid(child, 0)
    assert os.WIFSIGNALED(status), "the child was not killed where it should be"


class _Sends:
    """A delivery handler; ``find_outcome`` only when ``answer`` is given."""

    def __init__(self) -> None:
        self.calls = 0
        self.kill = False

    def __call__(self, request):
        self.calls += 1
        if self.kill:
            os.kill(os.getpid(), signal.SIGKILL)
        return Outcome(status=OutcomeStatus.SUCCEEDED)


class _LookedUp(_Sends):
    answer = OutcomeStatus.SUCCEEDED
    asked = 0

    def find_outcome(self, request):
        self.asked += 1
        return Outcome(status=self.answer)


def _sending(app, tenant_id, handler):
    _, (delivery_id,) = _queued(app, tenant_id)

    class _Plugin(FakePlugin):
        def handler_for(self, capability_id):
            return handler

    return ConnectorRegistry((_Plugin(),)), delivery_id


def _send(app, tenant_id, delivery_id) -> dict[str, object]:
    return tasks.send(
        _Sessions(app, tenant_id),
        SendArgs(delivery_id=delivery_id),
        _context(tenant_id),
    )


def _tick(app, tenant_id):
    return tasks.tick(_Sessions(app, tenant_id), object(), _context(tenant_id))


def _expire(url: str, delivery_id) -> None:
    engine = create_engine(url, poolclass=NullPool)
    with engine.begin() as db:
        db.execute(
            text(
                "UPDATE mod_intg.tenant_delivery_attempts"
                " SET leased_until = now() - interval '1 hour' WHERE id = :i"
            ),
            {"i": delivery_id},
        )
    engine.dispose()


@pytest.mark.parametrize("looked_up", [False, True])
def test_a_send_whose_worker_died_is_asked_about_before_a_person(
    app, organisations, migrated_scratch, monkeypatch, looked_up
):
    mine, _ = organisations
    handler = _LookedUp() if looked_up else _Sends()
    registry, delivery = _sending(app, mine, handler)
    _use(monkeypatch, registry)
    handler.kill = True
    _killed(migrated_scratch[1], lambda own: _send(own, mine, delivery))
    handler.kill = False
    assert _send(app, mine, delivery) == {"outcome": "not_run"}
    _expire(migrated_scratch[0], delivery)
    assert _tick(app, mine).counters["released"] == 1
    assert _runs(app, mine, f"intg.send:{delivery}") == 1
    expected = "delivered" if looked_up else "ask_person"
    assert _send(app, mine, delivery) == {"outcome": expected}
    assert _send(app, mine, delivery) == {"outcome": "not_run"}
    # The child's call is the only send there ever was.
    assert handler.calls == 0
    assert not looked_up or handler.asked == 1


@pytest.mark.parametrize(
    "answer, state",
    [
        (OutcomeStatus.RETRYABLE, "retryable"),
        (OutcomeStatus.RECONCILIATION_REQUIRED, "reconciliation_required"),
    ],
)
def test_an_unknown_result_asks_the_other_side_first(
    app, organisations, monkeypatch, answer, state
):
    mine, _ = organisations

    class _Lost(_LookedUp):
        def __call__(self, request):
            self.calls += 1
            raise TimeoutError("no answer")

    handler = _Lost()
    handler.answer = answer
    registry, delivery = _sending(app, mine, handler)
    _use(monkeypatch, registry)
    assert _send(app, mine, delivery) == {"outcome": state}
    assert (handler.calls, handler.asked) == (1, 1)


def test_two_runners_make_one_call(app, organisations, monkeypatch):
    mine, _ = organisations
    handler = _Sends()
    registry, delivery = _sending(app, mine, handler)
    _use(monkeypatch, registry)
    start, results = threading.Barrier(2), []

    def run() -> None:
        start.wait(10)
        results.append(_send(app, mine, delivery)["outcome"])

    threads = [threading.Thread(target=run) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert handler.calls == 1
    assert "delivered" in results and len(results) == 2


def test_an_outside_call_from_anywhere_but_a_task_is_refused(app, organisations):
    mine, _ = organisations
    handler = _Sends()
    registry, delivery = _sending(app, mine, handler)
    with app(mine) as db:
        row = db.get(dispatch.deliveries(mine), delivery)
        prepared = dispatch.prepare(db, row, registry=registry)
        db.commit()
    with pytest.raises(engine_context.OutsideTask):
        dispatch.invoke(prepared, registry=registry)
    assert handler.calls == 0


class _Said(Exception):
    def __init__(self, outcome: str, code: str) -> None:
        super().__init__("made up")
        self.engine_outcome = (outcome, code)


@pytest.mark.parametrize(
    "failure, paused, code",
    [
        (_Said("stop", "refused"), "stop", "refused"),
        (_Said("ask_person", "answer_unusable"), "ask_person", "answer_unusable"),
        (_Said("ask_person", "source_restored"), "ask_person", "source_restored"),
        (_Said("stop", "nothing we know"), None, None),
        (RuntimeError("made up"), None, None),
    ],
)
def test_stop_and_ask_a_person_pause_that_list_only(
    app, organisations, monkeypatch, failure, paused, code
):
    mine, _ = organisations
    handler, fine = _Pages("a"), _Pages("b")
    registry, job = _job(app, mine, handler)
    _, other_job = _job(app, mine, fine)
    _use(monkeypatch, registry)
    handler.fail = failure
    assert _poll(app, mine, job) == {"outcome": "failed", "code": "connector_raised"}
    state = _list(app, mine, job)
    assert (state["paused_as"], state["paused_code"]) == (paused, code)
    with app(mine) as db:
        due = {
            found.checkpoint_id
            for found in poll_schedule.due_polling_jobs(
                db, tenant_id=mine, now=datetime.now(UTC) + timedelta(days=1)
            )
        }
    assert other_job in due
    assert (job in due) == (paused is None)
    if paused:
        handler.fail = None
        assert _poll(app, mine, job) == {"outcome": "not_run"}
        with app(mine) as db:
            poll_schedule.resume_flow(
                db, tenant_id=mine, checkpoint_id=job, actor="made up"
            )
            db.commit()
        assert _poll(app, mine, job)["outcome"] == "read"


def _steps():
    """The steps of the database these cases use, to go back and on again."""
    from alembic.config import Config

    config = Config(str(isolation.REPO_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(isolation.REPO_ROOT / "alembic"))
    config.set_main_option(
        "version_locations",
        f"{isolation.KERNEL_VERSIONS} {isolation.INTEGRATION_VERSIONS}",
    )
    return config


def test_the_database_takes_every_word_that_pauses_and_the_step_goes_both_ways(
    app, organisations, migrated_scratch, monkeypatch
):
    """D-2508: the closed list and the database's check are the same words."""
    from alembic import command

    monkeypatch.setenv("MIGRATION_DATABASE_URL", migrated_scratch[0])
    mine, _ = organisations
    _registry, job = _job(app, mine, _Pages())

    def pause(outcome: str, code: str) -> None:
        with app(mine) as db:
            done = db.execute(
                text(
                    "UPDATE mod_intg.tenant_polling_checkpoints SET paused_as = :o,"
                    " paused_code = :c, paused_at = now() WHERE id = :i"
                ),
                {"o": outcome, "c": code, "i": job},
            )
            assert done.rowcount == 1
            db.commit()

    def paused() -> object:
        return _list(app, mine, job)["paused_code"]

    words = [(one, code) for one in PAUSING for code in OUTCOME_CODES[one]]
    assert ("ask_person", "source_restored") in words
    for outcome, code in words:
        pause(outcome, code)
        assert paused() == code
    with pytest.raises(DBAPIError, match="ck_tenant_checkpoints_paused"):
        pause("ask_person", "made_up")

    pause("ask_person", "source_restored")
    with pytest.raises(DBAPIError, match="ig_0036 downgrade refuses"):
        command.downgrade(_steps(), "ig_0035_source_compared")
    assert paused() == "source_restored"
    pause("ask_person", "answer_unusable")
    command.downgrade(_steps(), "ig_0035_source_compared")
    try:
        with pytest.raises(DBAPIError, match="ck_tenant_checkpoints_paused"):
            pause("ask_person", "source_restored")
        assert paused() == "answer_unusable"
    finally:
        command.upgrade(_steps(), "heads")
    assert paused() == "answer_unusable"
    pause("ask_person", "source_restored")
    assert paused() == "source_restored"


def test_the_longest_wait_is_fifteen_minutes(app, organisations, monkeypatch):
    """A flow's own longest wait is tried through the connection page."""
    mine, _ = organisations
    handler = _Pages()
    registry, job = _job(app, mine, handler)
    _use(monkeypatch, registry)
    handler.fail = RuntimeError("made up")
    for _ in range(12):
        _poll(app, mine, job)
    assert round(_list(app, mine, job)["wait"]) == 900


def test_more_behind_a_page_is_read_on_at_once(app, organisations, monkeypatch):
    mine, _ = organisations
    handler = _Pages()
    registry, job = _job(app, mine, handler)
    _use(monkeypatch, registry)
    real = polling.invoke_poll
    monkeypatch.setattr(
        tasks,
        "invoke_poll",
        lambda prepared, **k: SimpleNamespace(
            events=real(prepared, **k).events, next_cursor="on", has_more=True
        ),
    )
    _poll(app, mine, job)
    assert _runs(app, mine, f"intg.poll:{job}") == 1


def test_the_tick_queues_what_is_due_once(app, organisations, monkeypatch):
    mine, _ = organisations
    registry, job = _job(app, mine, _Pages())
    _, delivery = _sending(app, mine, _Sends())
    _use(monkeypatch, registry)
    _tick(app, mine)
    _tick(app, mine)
    assert _runs(app, mine, f"intg.poll:{job}") == 1
    assert _runs(app, mine, f"intg.send:{delivery}") == 1


def test_two_pages_that_lock_in_opposite_order_both_save(
    app, organisations, monkeypatch
):
    mine, _ = organisations
    handler = _Pages("p", "q")
    registry, job = _job(app, mine, handler)
    with app(mine) as db:
        installation = db.execute(
            text(
                "SELECT b.installation_id FROM mod_intg.tenant_capability_bindings b"
                " JOIN mod_intg.tenant_polling_checkpoints c"
                " ON c.capability_binding_id = b.id WHERE c.id = :c"
            ),
            {"c": job},
        ).scalar_one()
    meet = threading.Barrier(2)

    def page(first: str, second: str):
        def apply(db, record):
            _remove(db, first)
            try:
                meet.wait(2)
            except threading.BrokenBarrierError:
                pass  # the other one waits for the lists, as it should
            _remove(db, second)

        def _remove(db, kind):
            mapping.record_removed(
                db,
                tenant_id=mine,
                installation_id=installation,
                kind=kind,
                side="own",
                record_id=str(uuid.uuid4()),
            )

        return _flow(apply, (first, second))

    _use(monkeypatch, registry)
    _poll(app, mine, job)
    errors: list[BaseException] = []

    def run(flow, receipt_id) -> None:
        with app(mine) as db:
            try:
                _THREAD.flow = flow
                local.apply_waiting(
                    db,
                    tenant_id=mine,
                    receipt_ids=[receipt_id],
                )
                db.commit()
            except Exception as exc:  # asserted below
                errors.append(exc)

    handler.events = ("r", "s")
    _use(monkeypatch, registry, lambda db, record: (_ for _ in ()).throw(ValueError()))
    _poll(app, mine, job)
    with app(mine) as db:
        waiting = list(
            db.execute(
                text(
                    "SELECT id FROM mod_intg.tenant_inbox_receipts"
                    " WHERE state = 'retryable' AND installation_id = :i"
                ),
                {"i": installation},
            ).scalars()
        )
        db.execute(
            text(
                "UPDATE mod_intg.tenant_inbox_receipts SET next_attempt_at = NULL"
                " WHERE installation_id = :i AND state = 'retryable'"
            ),
            {"i": installation},
        )
        db.commit()
    assert len(waiting) == 2
    threads = [
        threading.Thread(target=run, args=(page("one", "two"), waiting[0])),
        threading.Thread(target=run, args=(page("two", "one"), waiting[1])),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert errors == []
    assert _list(app, mine, job)["done"] == 4


def test_a_page_the_database_ended_is_run_again_and_nothing_moved(
    app, organisations, monkeypatch
):
    mine, _ = organisations
    handler = _Pages("a")
    registry, job = _job(app, mine, handler)

    def apply(db, record):
        orig = SimpleNamespace(sqlstate="40P01")
        raise OperationalError("made up", {}, orig)

    _use(monkeypatch, registry, apply)
    with pytest.raises(DBAPIError):
        _poll(app, mine, job)
    state = _list(app, mine, job)
    assert (state["version"], state["kept"], state["last_failure_code"]) == (1, 0, None)


def test_the_runner_runs_the_queued_poll_and_it_commits_its_own_steps(
    app, organisations, monkeypatch
):
    """Through the runner's own ``execute``: the declared task, its arguments,
    its session blocks and the run's end."""
    mine, _ = organisations
    registry, job = _job(app, mine, _Pages("a"))
    _use(monkeypatch, registry)
    with app(mine) as db:
        run_id = tasks.queue_poll(db, tenant_id=mine, checkpoint_id=job)
        token = uuid.uuid4()
        db.execute(
            text(
                f"UPDATE {TIMERS_SCHEMA}.task_runs SET status = 'running',"
                " run_token = :token, wake_event_id = NULL,"
                " lease_until = now() + interval '90 seconds' WHERE id = :id"
            ),
            {"token": token, "id": run_id},
        )
        db.commit()

    class _Runtime:
        @contextmanager
        def tenant_session(self, tenant_id):
            with app(tenant_id) as db:
                yield db
                db.commit()

    outcome = worker.execute(
        _Runtime(),
        None,
        tenant_id=mine,
        run_id=run_id,
        token=token,
        attempt=1,
        kind="task",
        task=tasks.POLL,
        args={"checkpoint_id": str(job)},
    )
    assert outcome["outcome"] == "succeeded", outcome
    assert _list(app, mine, job)["links"] == 1


def test_the_engines_handlers_never_close_a_session():
    """The runner counts a closed session as success; ours never close one."""
    for part in (tasks, local):
        assert ".close(" not in inspect.getsource(part)


def test_the_package_is_imported_without_a_database():
    """A connector imports it; nothing may open or configure a database then."""
    subprocess.run(
        [sys.executable, "-c", "import dotmac_integration"],
        env={"PYTHONPATH": os.pathsep.join(sys.path)},
        check=True,
        timeout=60,
    )
