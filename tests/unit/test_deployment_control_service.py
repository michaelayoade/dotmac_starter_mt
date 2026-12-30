"""Environments, servers and deployments: the rules of the service.

In-memory SQLite, logic only. The database's own guarantees (one active
deployment under concurrency, fixed orders, grants, upgrade and downgrade) are
proven on PostgreSQL in `tests/test_deployment_control_platform_isolation.py`.
"""

from __future__ import annotations

import base64
import uuid
from collections.abc import Generator
from datetime import UTC, datetime, timedelta

import pytest
from dotmac_deployment_control import (
    SECOND_STEP_ACTIONS,
    AbandonCommand,
    AssignServerCommand,
    ConfirmDeploymentCommand,
    ConfirmServerCommand,
    ContactReport,
    DeploymentCommand,
    DeploymentControlError,
    DeploymentInProgressError,
    DeploymentStatus,
    DesiredDeployment,
    ExpectedStateError,
    FinishReport,
    GoBackCommand,
    ProposeDeploymentCommand,
    RegisterServerCommand,
    RegisterTargetCommand,
    RemoveServerCommand,
    ReportRefusedError,
    RestoreCommand,
    SecondPersonRequiredError,
    SecondStepRequiredError,
    SetDesiredStateCommand,
    SetEnvironmentRulesCommand,
    StartDeploymentCommand,
    StepReport,
    TargetStatus,
    TargetTransitionCommand,
    TransitionRefusedError,
    TryAgainCommand,
    UpdateAgentCommand,
    abandon_deployment,
    assign_server,
    cancel_deployment,
    confirm_deployment,
    confirm_server,
    decommission_target,
    expire_deployment,
    expire_overdue,
    finish_deployment,
    get_deployment,
    get_server,
    get_target,
    go_back,
    history,
    module,
    pending_orders,
    propose_deployment,
    record_server_contact,
    register_server,
    register_target,
    remove_server,
    report_step,
    restore,
    resume_target,
    running_image,
    set_desired_state,
    set_environment_rules,
    start_deployment,
    suspend_target,
    try_again,
    update_agent,
    withdraw_deployment,
)
from dotmac_deployment_control import service as control_service
from dotmac_kernel.audit import PlatformAuditEvent
from dotmac_kernel.audit_actions import AuditActionRegistry, install_audit_actions
from dotmac_kernel.models import Base
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.orm import Session, sessionmaker

V1 = "registry.example/app@sha256:" + "1" * 64
V2 = "registry.example/app@sha256:" + "2" * 64
V3 = "registry.example/app@sha256:" + "3" * 64
COMMIT = "a" * 40
WHO = {"actor_ref": "person", "second_step_done": True}


@pytest.fixture(autouse=True)
def _installed_module_audit_actions() -> None:
    install_audit_actions(AuditActionRegistry.from_manifests([module]))


class _Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 9, 1, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        self.now += timedelta(seconds=1)
        return self.now


@pytest.fixture(autouse=True)
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    value = _Clock()
    monkeypatch.setattr(control_service, "_control_now", value)
    return value


@pytest.fixture
def db() -> Generator[Session, None, None]:
    engine = create_engine("sqlite://", future=True)

    @event.listens_for(engine, "connect")
    def _attach(dbapi_connection, _record):  # type: ignore[no-untyped-def]
        # pysqlite does not emit BEGIN on its own, which leaves SAVEPOINT
        # semantics broken — and every command runs inside one.
        dbapi_connection.isolation_level = None
        dbapi_connection.execute("ATTACH DATABASE ':memory:' AS mod_deploy")

    @event.listens_for(engine, "begin")
    def _emit_begin(connection):  # type: ignore[no-untyped-def]
        connection.exec_driver_sql("BEGIN")

    Base.metadata.create_all(
        engine,
        tables=[
            table
            for table in Base.metadata.tables.values()
            if table.schema == "mod_deploy"
            or table.name
            in {
                "platform_idempotency_records",
                "platform_audit_events",
                "platform_admins",
                "platform_outbox_events",
            }
        ],
    )
    session = sessionmaker(bind=engine, autocommit=False, autoflush=False)()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _cmd() -> str:
    return f"cmd-{uuid.uuid4().hex}"


def _key() -> str:
    return base64.b64encode(uuid.uuid4().bytes * 2).decode()


def _server(db: Session, name: str = "host-a"):  # type: ignore[no-untyped-def]
    server = register_server(db, RegisterServerCommand(_cmd(), name, **WHO))
    return confirm_server(
        db,
        ConfirmServerCommand(_cmd(), server.id, _key(), server.record_version, **WHO),
    )


def _desired(db: Session, target_id: uuid.UUID, **values: object):  # type: ignore[no-untyped-def]
    return set_desired_state(
        db,
        SetDesiredStateCommand(
            _cmd(), target_id, DesiredDeployment(release_ref="r", spec=values)
        ),
    )


def _environment(db: Session, server, ref: str = "erp-test"):  # type: ignore[no-untyped-def]
    target = register_target(
        db, RegisterTargetCommand(_cmd(), ref, "acme", "erp", "test")
    )
    target = _desired(db, target.id, address="app.example")
    return assign_server(
        db,
        AssignServerCommand(_cmd(), target.id, server.id, target.record_version, **WHO),
    )


def _propose(db: Session, target_id: uuid.UUID, operation: str, image=None):  # type: ignore[no-untyped-def]
    return propose_deployment(
        db,
        ProposeDeploymentCommand(
            _cmd(),
            target_id,
            operation,
            image,
            source_commit=None
            if operation in ("report", "back_up", "rehearse_backup")
            else COMMIT,
        ),
    )


def _start(db: Session, deployment):  # type: ignore[no-untyped-def]
    return start_deployment(
        db,
        StartDeploymentCommand(_cmd(), deployment.id, deployment.record_version, **WHO),
    )


def _finish(db: Session, item, result="succeeded", **fields: object):  # type: ignore[no-untyped-def]
    values: dict[str, object] = {
        "server_id": item.server_id,
        "order_number": item.order_number,
        "result": result,
    }
    if item.operation == "prepare" and result == "succeeded":
        values.update(prepare_id=f"p-{item.order_number}", closes_app=False)
    values.update(fields)
    return finish_deployment(db, FinishReport(**values))  # type: ignore[arg-type]


def _step(db: Session, item, **fields: object):  # type: ignore[no-untyped-def]
    values: dict[str, object] = {
        "server_id": item.server_id,
        "order_number": item.order_number,
        "step": "migrate",
        "state": "done",
        "time": datetime(2026, 9, 1, tzinfo=UTC),
    }
    values.update(fields)
    return report_step(db, StepReport(**values))  # type: ignore[arg-type]


def _adopt(db: Session, target_id: uuid.UUID, image: str = V1) -> None:
    order = _start(db, _propose(db, target_id, "report"))
    _finish(db, order, running_image=image)


def _prepare(db: Session, target_id: uuid.UUID, image: str, *, closed: bool):  # type: ignore[no-untyped-def]
    item = _start(db, _propose(db, target_id, "prepare", image))
    return _finish(
        db, item, running_image=running_image(db, target_id), closes_app=closed
    )


def _deploy(  # type: ignore[no-untyped-def]
    db: Session, target_id: uuid.UUID, image: str, *, closed: bool = False
):
    _prepare(db, target_id, image, closed=closed)
    item = _start(db, _propose(db, target_id, "deploy", image))
    return _finish(
        db,
        item,
        running_image=image,
        database_changed=True,
        backup_ref=f"b-{item.order_number}",
    )


def _rules(db: Session, target_id: uuid.UUID, *, second=False, minutes=0):  # type: ignore[no-untyped-def]
    target = get_target(db, target_id)
    assert target is not None
    return set_environment_rules(
        db,
        SetEnvironmentRulesCommand(
            _cmd(), target_id, second, minutes, target.record_version, **WHO
        ),
    )


def _waiting_deploy(db: Session, target_id: uuid.UUID, image: str):  # type: ignore[no-untyped-def]
    """A successful deploy the server still waits to have confirmed."""
    _rules(db, target_id, minutes=10)
    _prepare(db, target_id, image, closed=False)
    item = _start(db, _propose(db, target_id, "deploy", image))
    return _finish(
        db,
        item,
        running_image=image,
        database_changed=True,
        backup_ref=f"b-{item.order_number}",
        confirm_by=datetime(2026, 9, 1, tzinfo=UTC),
    )


def _go_back(db: Session, target_id: uuid.UUID):  # type: ignore[no-untyped-def]
    return go_back(db, GoBackCommand(_cmd(), target_id, actor_ref="person"))


@pytest.fixture
def server(db: Session):  # type: ignore[no-untyped-def]
    return _server(db)


@pytest.fixture
def env(db: Session, server):  # type: ignore[no-untyped-def]
    target = _environment(db, server)
    _adopt(db, target.id)
    return target


class TestOrders:
    def test_nothing_is_deployed_before_the_running_version_is_reported(
        self, db: Session, server
    ) -> None:
        target = _environment(db, server)
        with pytest.raises(TransitionRefusedError, match="not known"):
            _propose(db, target.id, "prepare", V2)

    def test_deploy_needs_a_prepare_of_the_same_image_and_values(
        self, db: Session, env
    ) -> None:
        with pytest.raises(TransitionRefusedError, match="prepare this image"):
            _start(db, _propose(db, env.id, "deploy", V2))
        _prepare(db, env.id, V2, closed=False)
        with pytest.raises(TransitionRefusedError, match="prepare this image"):
            _start(db, _propose(db, env.id, "deploy", V3))
        _desired(db, env.id, address="other.example")
        with pytest.raises(TransitionRefusedError, match="prepare this image"):
            _start(db, _propose(db, env.id, "deploy", V2))

    def test_an_old_prepare_is_not_good_enough(
        self, db: Session, env, clock: _Clock
    ) -> None:
        _prepare(db, env.id, V2, closed=False)
        proposal = _propose(db, env.id, "deploy", V2)
        clock.now += timedelta(hours=25)
        with pytest.raises(TransitionRefusedError, match="prepare this image"):
            _start(db, proposal)

    def test_a_later_unstarted_prepare_does_not_hide_a_good_one(
        self, db: Session, env
    ) -> None:
        _prepare(db, env.id, V2, closed=False)
        _propose(db, env.id, "prepare", V2)
        assert _start(db, _propose(db, env.id, "deploy", V2)).status == "ordered"

    def test_values_changed_after_the_proposal_refuse_the_start(
        self, db: Session, env
    ) -> None:
        proposal = _propose(db, env.id, "prepare", V2)
        _desired(db, env.id, address="other.example")
        with pytest.raises(TransitionRefusedError, match="values changed"):
            _start(db, proposal)

    def test_running_version_changed_after_the_proposal_refuses_the_start(
        self, db: Session, env
    ) -> None:
        stale = _propose(db, env.id, "prepare", V2)
        _adopt(db, env.id, V3)
        with pytest.raises(TransitionRefusedError, match="running version changed"):
            _start(db, stale)

    def test_the_order_carries_what_the_server_needs(self, db: Session, env) -> None:
        item = _start(db, _propose(db, env.id, "prepare", V2))
        (order,) = pending_orders(db, item.server_id)
        document = order.as_mapping()
        assert document["schema"] == "dotmac.deployment-order/v1"
        assert document["environment"] == "erp-test"
        assert document["order_number"] == item.order_number
        assert document["source_commit"] == COMMIT
        assert (document["prepare_id"], document["backup_ref"]) == (None, None)
        assert document["image"] == V2
        assert document["expected_running_image"] == V1
        assert document["values"] == {"address": "app.example"}
        assert order.not_after - order.issued_at == timedelta(minutes=15)

    def test_a_tag_is_not_an_image(self, db: Session, env) -> None:
        with pytest.raises(DeploymentControlError, match="tag"):
            _propose(db, env.id, "prepare", "registry.example/app:latest")

    def test_one_active_deployment_per_environment_and_it_is_named(
        self, db: Session, env
    ) -> None:
        second = _propose(db, env.id, "prepare", V3)
        first = _start(db, _propose(db, env.id, "prepare", V2))
        with pytest.raises(DeploymentInProgressError) as caught:
            _start(db, second)
        assert caught.value.deployment_id == first.id

    def test_order_numbers_rise_per_server_and_are_never_reused(
        self, db: Session, server, env
    ) -> None:
        other = _environment(db, server, "sub-test")
        numbers = [
            _start(db, _propose(db, target.id, "report")).order_number
            for target in (env, other)
        ]
        assert numbers[1] == numbers[0] + 1
        current = get_server(db, server.id)
        assert current is not None and current.last_order_number == numbers[1]
        remove_server(
            db,
            RemoveServerCommand(
                _cmd(), server.id, current.record_version, "rebuild", **WHO
            ),
        )
        again = _server(db)
        assert again.id != server.id and again.last_order_number == numbers[1]

    def test_an_expired_order_releases_the_environment(
        self, db: Session, env, clock: _Clock
    ) -> None:
        item = _start(db, _propose(db, env.id, "prepare", V2))
        command = DeploymentCommand(_cmd(), item.id, item.record_version)
        with pytest.raises(TransitionRefusedError, match="can still be taken up"):
            expire_deployment(db, command)
        clock.now += timedelta(minutes=16)
        assert pending_orders(db, item.server_id) == ()
        assert expire_deployment(db, command).status == "expired"
        assert _start(db, _propose(db, env.id, "prepare", V2)).status == "ordered"

    def test_cancel_drops_a_proposal_and_not_an_order(self, db: Session, env) -> None:
        proposal = _propose(db, env.id, "prepare", V2)
        cancelled = cancel_deployment(
            db, DeploymentCommand(_cmd(), proposal.id, proposal.record_version)
        )
        assert cancelled.status == "cancelled"
        item = _start(db, _propose(db, env.id, "prepare", V2))
        with pytest.raises(TransitionRefusedError):
            cancel_deployment(
                db, DeploymentCommand(_cmd(), item.id, item.record_version)
            )

    def test_a_repeated_command_is_applied_once(self, db: Session, env) -> None:
        proposal = _propose(db, env.id, "report")
        command = StartDeploymentCommand(
            _cmd(), proposal.id, proposal.record_version, **WHO
        )
        first = start_deployment(db, command)
        second = start_deployment(db, command)
        assert first.order_number == second.order_number

    def test_a_stale_version_is_refused(self, db: Session, env) -> None:
        proposal = _propose(db, env.id, "report")
        with pytest.raises(ExpectedStateError):
            start_deployment(db, StartDeploymentCommand(_cmd(), proposal.id, 99, **WHO))


class TestReports:
    def test_a_step_starts_the_order_and_a_repeat_changes_nothing(
        self, db: Session, env
    ) -> None:
        item = _start(db, _propose(db, env.id, "prepare", V2))
        running = _step(db, item)
        assert running.status == "running"
        count = select(func.count()).select_from(PlatformAuditEvent)
        before = db.execute(count).scalar_one()
        again = _step(db, item)
        assert again.record_version == running.record_version
        assert len(again.steps) == 1
        assert db.execute(count).scalar_one() == before
        assert len(_step(db, item, state="failed").steps) == 2

    def test_late_and_out_of_order_steps_are_kept_and_reopen_nothing(
        self, db: Session, env
    ) -> None:
        item = _start(db, _propose(db, env.id, "report"))
        _step(db, item, time=datetime(2026, 9, 2, tzinfo=UTC))
        _finish(db, item, running_image=V1)
        late = _step(db, item, step="check", state="skipped")
        assert late.status == "succeeded"
        assert [step.name for step in late.steps] == ["check", "migrate"]

    def test_a_repeated_finish_is_accepted_and_a_different_one_refused(
        self, db: Session, env
    ) -> None:
        item = _start(db, _propose(db, env.id, "report"))
        first = _finish(db, item, running_image=V1)
        again = _finish(db, item, running_image=V1)
        assert again.record_version == first.record_version
        with pytest.raises(ReportRefusedError, match="differently"):
            _finish(db, item, "failed_unchanged", running_image=V2)

    def test_a_report_after_expiry_is_recorded(
        self, db: Session, env, clock: _Clock
    ) -> None:
        _prepare(db, env.id, V2, closed=False)
        item = _start(db, _propose(db, env.id, "deploy", V2))
        clock.now += timedelta(minutes=16)
        expire_deployment(db, DeploymentCommand(_cmd(), item.id, item.record_version))
        assert _step(db, item).status == "running"
        assert _finish(db, item, running_image=V2).status == "succeeded"
        assert running_image(db, env.id) == V2

    def test_another_server_cannot_report_on_this_order(self, db: Session, env) -> None:
        other = _server(db, "host-b")
        item = _start(db, _propose(db, env.id, "report"))
        with pytest.raises(ReportRefusedError, match="no such order"):
            _step(db, item, server_id=other.id)
        with pytest.raises(ReportRefusedError, match="no such order"):
            _finish(db, item, server_id=other.id, running_image=V1)
        with pytest.raises(ReportRefusedError, match="no such order"):
            _finish(db, item, order_number=item.order_number + 1, running_image=V1)

    def test_tool_output_is_not_a_code(self, db: Session, env) -> None:
        item = _start(db, _propose(db, env.id, "report"))
        with pytest.raises(DeploymentControlError):
            _step(db, item, step="Error: password for db was rejected")

    def test_a_result_that_contradicts_the_order_is_refused(
        self, db: Session, env
    ) -> None:
        _prepare(db, env.id, V2, closed=False)
        item = _start(db, _propose(db, env.id, "deploy", V2))
        with pytest.raises(ReportRefusedError):
            _finish(db, item, running_image=V1)
        with pytest.raises(ReportRefusedError):
            _finish(db, item, "went_back", running_image=V3)
        with pytest.raises(ReportRefusedError):
            _finish(db, item, "failed_unchanged")
        with pytest.raises(ReportRefusedError, match="database too"):
            _finish(
                db,
                item,
                "failed_unchanged",
                running_image=V1,
                database_changed=True,
            )
        with pytest.raises(ReportRefusedError, match="closed deploy"):
            _finish(db, item, "needs_choice", running_image=V1, database_changed=True)
        _step(db, item)
        with pytest.raises(ReportRefusedError, match="cannot be refused"):
            _finish(db, item, "refused", code="expired")
        assert _finish(db, item, "went_back", running_image=V1).status == ("went_back")

    def test_a_refused_order_releases_the_environment(self, db: Session, env) -> None:
        item = _start(db, _propose(db, env.id, "report"))
        with pytest.raises(ReportRefusedError, match="code"):
            _finish(db, item, "refused")
        _finish(db, item, "refused", code="expired")
        assert running_image(db, env.id) == V1
        assert _start(db, _propose(db, env.id, "report")).status == "ordered"


class TestGoingBackAndRestoring:
    def test_go_back_returns_to_the_recorded_previous_version(
        self, db: Session, env
    ) -> None:
        _deploy(db, env.id, V2)
        back = _go_back(db, env.id)
        assert (back.image, back.expected_running_image) == (V1, V2)
        _finish(db, _start(db, back), running_image=V1)
        assert running_image(db, env.id) == V1
        with pytest.raises(TransitionRefusedError, match="no previous version"):
            _go_back(db, env.id)

    def test_a_repeat_that_changed_nothing_keeps_the_previous_version(
        self, db: Session, env
    ) -> None:
        _deploy(db, env.id, V2)
        _prepare(db, env.id, V2, closed=False)
        item = _start(db, _propose(db, env.id, "deploy", V2))
        _finish(db, item, running_image=V2)
        assert _go_back(db, env.id).image == V1

    def test_a_closed_deploy_cannot_be_gone_back_from(self, db: Session, env) -> None:
        deployed = _deploy(db, env.id, V2, closed=True)
        with pytest.raises(TransitionRefusedError, match="restore the backup"):
            _go_back(db, env.id)
        with pytest.raises(TransitionRefusedError, match="type the environment"):
            restore(
                db,
                RestoreCommand(_cmd(), deployed.id, "erp", "person", "made-up reason"),
            )
        proposal = restore(
            db,
            RestoreCommand(_cmd(), deployed.id, "erp-test", "person", "made-up reason"),
        )
        item = _start(db, proposal)
        (order,) = pending_orders(db, item.server_id)
        assert order.backup_ref == deployed.backup_ref
        assert (order.image, proposal.image) == (None, V1)
        assert _finish(db, item, running_image=V1).status == "succeeded"

    def _stopped(self, db: Session, env):  # type: ignore[no-untyped-def]
        """A closed deploy that changed the database and then failed."""
        _prepare(db, env.id, V2, closed=True)
        item = _start(db, _propose(db, env.id, "deploy", V2))
        return _finish(
            db,
            item,
            "needs_choice",
            running_image=V1,
            database_changed=True,
            backup_ref="b-1",
        )

    def test_a_stopped_closed_deploy_can_be_tried_again(self, db: Session, env) -> None:
        stopped = self._stopped(db, env)
        with pytest.raises(TransitionRefusedError, match="waits for a choice"):
            _propose(db, env.id, "prepare", V3)
        item = _start(db, try_again(db, TryAgainCommand(_cmd(), env.id, "person")))
        (order,) = pending_orders(db, item.server_id)
        assert (order.operation, order.image) == ("try_again", V2)
        assert order.prepare_id == stopped.prepare_id
        assert order.closes_app is True and order.values
        done = _finish(
            db, item, running_image=V2, database_changed=True, backup_ref="b-2"
        )
        assert done.status == "succeeded"
        with pytest.raises(TransitionRefusedError, match="asks for a choice"):
            try_again(db, TryAgainCommand(_cmd(), env.id, "person"))

    def test_a_stopped_closed_deploy_can_be_restored_twice(
        self, db: Session, env
    ) -> None:
        stopped = self._stopped(db, env)
        command = RestoreCommand(
            _cmd(), stopped.id, "erp-test", "person", "made-up reason"
        )
        item = _start(db, restore(db, command))
        _finish(db, item, "needs_choice", running_image=V1, database_changed=True)
        again = restore(
            db,
            RestoreCommand(_cmd(), stopped.id, "erp-test", "person", "made-up reason"),
        )
        item = _start(db, again)
        _finish(db, item, running_image=V1, database_changed=True)
        with pytest.raises(TransitionRefusedError, match="newest closed deploy"):
            restore(
                db,
                RestoreCommand(
                    _cmd(), stopped.id, "erp-test", "person", "made-up reason"
                ),
            )

    def test_an_older_backup_is_not_a_way_back(self, db: Session, env) -> None:
        first = _deploy(db, env.id, V2, closed=True)
        _deploy(db, env.id, V3, closed=True)
        with pytest.raises(TransitionRefusedError, match="newest closed deploy"):
            restore(
                db,
                RestoreCommand(
                    _cmd(), first.id, "erp-test", "person", "made-up reason"
                ),
            )


class TestReviewFindings:
    """One test for each point of the S3 review of 2026-12-22."""

    def test_m1_no_go_back_once_a_later_deploy_may_have_changed_the_database(
        self, db: Session, env
    ) -> None:
        _deploy(db, env.id, V2)
        proposal = _go_back(db, env.id)
        _prepare(db, env.id, V3, closed=False)
        item = _start(db, _propose(db, env.id, "deploy", V3))
        _finish(db, item, "went_back", running_image=V2, database_changed=True)
        with pytest.raises(TransitionRefusedError, match="tried on this database"):
            _go_back(db, env.id)
        with pytest.raises(TransitionRefusedError, match="tried on this database"):
            _start(db, proposal)

    def test_m2_order_numbers_never_fall_behind_the_clock(
        self, db: Session, env, clock: _Clock
    ) -> None:
        item = _start(db, _propose(db, env.id, "report"))
        assert item.order_number >= int(clock.now.timestamp())

    @pytest.mark.parametrize("value", [{"a": ["x"]}, "x\ny=1", "x\u2028y", 3, None])
    def test_m4_values_are_single_line_texts(
        self, db: Session, env, value: object
    ) -> None:
        with pytest.raises(DeploymentControlError, match="text without"):
            _desired(db, env.id, address=value)

    def test_s1_a_prepare_ends_when_anything_is_deployed(
        self, db: Session, env
    ) -> None:
        _prepare(db, env.id, V3, closed=False)
        _deploy(db, env.id, V2)
        _finish(db, _start(db, _go_back(db, env.id)), running_image=V1)
        with pytest.raises(TransitionRefusedError, match="prepare this image"):
            _start(db, _propose(db, env.id, "deploy", V3))

    def test_s2_an_expired_order_that_reports_is_running_again(
        self, db: Session, env, clock: _Clock
    ) -> None:
        item = _start(db, _propose(db, env.id, "report"))
        clock.now += timedelta(minutes=16)
        expire_deployment(db, DeploymentCommand(_cmd(), item.id, item.record_version))
        assert _step(db, item).status == "running"

    def test_s2_with_another_order_active_both_stay_visible(
        self, db: Session, env, clock: _Clock
    ) -> None:
        item = _start(db, _propose(db, env.id, "report"))
        clock.now += timedelta(minutes=16)
        other = _start(db, _propose(db, env.id, "report"))
        late = _step(db, item)
        assert late.status == "expired" and late.started_at is not None
        assert get_deployment(db, other.id).status == "ordered"  # type: ignore[union-attr]

    def test_s3_an_untaken_order_does_not_block(
        self, db: Session, env, clock: _Clock
    ) -> None:
        item = _start(db, _propose(db, env.id, "report"))
        clock.now += timedelta(days=30)
        assert _start(db, _propose(db, env.id, "report")).status == "ordered"
        assert get_deployment(db, item.id).status == "expired"  # type: ignore[union-attr]
        clock.now += timedelta(minutes=16)
        assert expire_overdue(db) == 1
        assert expire_overdue(db) == 0

    def test_s4_a_running_order_can_be_abandoned_with_a_reason(
        self, db: Session, env
    ) -> None:
        item = _step(db, _start(db, _propose(db, env.id, "report")))
        with pytest.raises(DeploymentControlError, match="say why"):
            abandon_deployment(
                db,
                AbandonCommand(_cmd(), item.id, item.record_version, " ", **WHO),
            )
        ended = abandon_deployment(
            db, AbandonCommand(_cmd(), item.id, item.record_version, "lost", **WHO)
        )
        assert ended.status == "abandoned"
        assert _start(db, _propose(db, env.id, "report")).status == "ordered"

    def test_s5_only_the_newest_backup_even_after_a_failure(
        self, db: Session, env
    ) -> None:
        first = _deploy(db, env.id, V2, closed=True)
        _prepare(db, env.id, V3, closed=True)
        item = _start(db, _propose(db, env.id, "deploy", V3))
        _finish(db, item, "failed_unchanged", running_image=V2, backup_ref="b-new")
        with pytest.raises(TransitionRefusedError, match="newest closed deploy"):
            restore(
                db,
                RestoreCommand(
                    _cmd(), first.id, "erp-test", "person", "made-up reason"
                ),
            )

    def test_s6_go_back_sends_no_values(self, db: Session, env) -> None:
        _deploy(db, env.id, V2)
        item = _start(db, _go_back(db, env.id))
        (order,) = pending_orders(db, item.server_id)
        assert order.values == {}
        assert (order.image, order.source_commit) == (None, None)

    def test_s8_each_listed_action_needs_the_second_step(
        self, db: Session, server, env
    ) -> None:
        assert "deploy" in SECOND_STEP_ACTIONS
        _prepare(db, env.id, V2, closed=False)
        proposal = _propose(db, env.id, "deploy", V2)
        current = get_server(db, server.id)
        assert current is not None
        for attempt in (
            lambda: start_deployment(
                db,
                StartDeploymentCommand(
                    _cmd(), proposal.id, proposal.record_version, actor_ref="person"
                ),
            ),
            lambda: register_server(db, RegisterServerCommand(_cmd(), "new")),
            lambda: remove_server(
                db,
                RemoveServerCommand(
                    _cmd(), server.id, current.record_version, "x", "person"
                ),
            ),
        ):
            with pytest.raises(SecondStepRequiredError):
                attempt()

    def test_s9_an_unknown_step_state_is_refused(self, db: Session, env) -> None:
        item = _start(db, _propose(db, env.id, "report"))
        with pytest.raises(ReportRefusedError, match="step state"):
            _step(db, item, state="nonsense")

    def test_s10_a_server_keeps_what_its_agent_last_said(
        self, db: Session, server, env, clock: _Clock
    ) -> None:
        report = ContactReport(server.id, "1.0.0", 10, 20, {"erp-test": V1})
        seen = record_server_contact(db, report)
        assert (seen.agent_version, seen.free_disk_bytes) == ("1.0.0", 10)
        count = select(func.count()).select_from(PlatformAuditEvent)
        before = db.execute(count).scalar_one()
        clock.now += timedelta(seconds=15)
        later = record_server_contact(db, report)
        assert later.last_contact_at != seen.last_contact_at
        assert later.record_version == seen.record_version
        assert db.execute(count).scalar_one() == before

    def test_s11_start_restore_and_removal_name_a_person(
        self, db: Session, server, env
    ) -> None:
        proposal = _propose(db, env.id, "report")
        current = get_server(db, server.id)
        assert current is not None
        for attempt in (
            lambda: start_deployment(
                db,
                StartDeploymentCommand(_cmd(), proposal.id, proposal.record_version),
            ),
            lambda: restore(
                db,
                RestoreCommand(
                    _cmd(), proposal.id, "erp-test", "person", "made-up reason"
                ),
            ),
            lambda: remove_server(
                db,
                RemoveServerCommand(
                    _cmd(),
                    server.id,
                    current.record_version,
                    "x",
                    second_step_done=True,
                ),
            ),
        ):
            with pytest.raises(DeploymentControlError, match="names the person"):
                attempt()

    def test_s12_a_suspended_environment_can_be_resumed(self, db: Session, env) -> None:
        suspend_target(db, TargetTransitionCommand(_cmd(), env.id))
        resumed = resume_target(db, TargetTransitionCommand(_cmd(), env.id))
        assert resumed.status == TargetStatus.ACTIVE
        assert _propose(db, env.id, "prepare", V2).status == "proposed"


class TestServersAndEnvironments:
    def test_a_pending_server_takes_no_environment(self, db: Session, env) -> None:
        pending = register_server(db, RegisterServerCommand(_cmd(), "host-new", **WHO))
        target = get_target(db, env.id)
        assert target is not None
        with pytest.raises(TransitionRefusedError, match="pending"):
            assign_server(
                db,
                AssignServerCommand(
                    _cmd(), env.id, pending.id, target.record_version, **WHO
                ),
            )

    def test_removing_a_server_abandons_its_orders_and_ends_its_reports(
        self, db: Session, server, env
    ) -> None:
        item = _start(db, _propose(db, env.id, "report"))
        current = get_server(db, server.id)
        assert current is not None
        remove_server(
            db,
            RemoveServerCommand(
                _cmd(), server.id, current.record_version, "lost", **WHO
            ),
        )
        ended = get_deployment(db, item.id)
        assert ended is not None
        assert ended.status == DeploymentStatus.ABANDONED
        target = get_target(db, env.id)
        assert target is not None and target.server_id is None
        with pytest.raises(ReportRefusedError, match="active servers"):
            _finish(db, item, running_image=V1)

    def test_a_key_is_never_accepted_twice(self, db: Session) -> None:
        key = _key()
        first = register_server(db, RegisterServerCommand(_cmd(), "a", **WHO))
        confirm_server(db, ConfirmServerCommand(_cmd(), first.id, key, 1, **WHO))
        second = register_server(db, RegisterServerCommand(_cmd(), "b", **WHO))
        with pytest.raises(TransitionRefusedError, match="already belongs"):
            confirm_server(db, ConfirmServerCommand(_cmd(), second.id, key, 1, **WHO))

    def test_suspended_and_decommissioned_environments_take_no_deploy(
        self, db: Session, env
    ) -> None:
        current = get_target(db, env.id)
        assert current is not None
        suspended = suspend_target(
            db,
            TargetTransitionCommand(
                _cmd(), env.id, expected_version=current.record_version
            ),
        )
        assert suspended.status == TargetStatus.SUSPENDED
        with pytest.raises(TransitionRefusedError, match="suspended"):
            _propose(db, env.id, "prepare", V2)
        _start(db, _propose(db, env.id, "report"))
        with pytest.raises(DeploymentInProgressError):
            decommission_target(db, TargetTransitionCommand(_cmd(), env.id))

    def test_history_is_newest_first_and_every_change_is_audited(
        self, db: Session, env
    ) -> None:
        _deploy(db, env.id, V2)
        assert [item.operation for item in history(db, env.id)] == [
            "deploy",
            "prepare",
            "report",
        ]
        actions = set(
            db.execute(select(PlatformAuditEvent.action).distinct()).scalars()
        )
        assert actions == set(module.audit_actions)


class TestTheFourOtherOrders:
    def _update(self, db: Session, server_id: uuid.UUID):  # type: ignore[no-untyped-def]
        return update_agent(
            db, UpdateAgentCommand(_cmd(), server_id, V3, COMMIT, "person")
        )

    def test_back_up_and_rehearse_name_no_image_and_change_nothing(
        self, db: Session, env
    ) -> None:
        item = _start(db, _propose(db, env.id, "back_up"))
        (order,) = pending_orders(db, item.server_id)
        assert (order.operation, order.image, order.values) == ("back_up", None, {})
        assert order.expected_running_image == V1
        with pytest.raises(ReportRefusedError, match="changes no database"):
            _finish(db, item, running_image=V1, database_changed=True)
        _finish(db, item, running_image=V1, backup_ref="b-9")
        item = _start(db, _propose(db, env.id, "rehearse_backup"))
        with pytest.raises(ReportRefusedError, match="no backup"):
            _finish(db, item, running_image=V1, backup_ref="b-9")
        assert _finish(db, item, running_image=V1).status == "succeeded"

    def test_confirm_is_for_the_newest_deploy_only(self, db: Session, env) -> None:
        def confirm():  # type: ignore[no-untyped-def]
            return confirm_deployment(
                db, ConfirmDeploymentCommand(_cmd(), env.id, "person")
            )

        with pytest.raises(TransitionRefusedError, match="no newest deploy"):
            confirm()
        _waiting_deploy(db, env.id, V2)
        item = _start(db, confirm())
        (order,) = pending_orders(db, item.server_id)
        assert (order.operation, order.image) == ("confirm", None)
        assert order.expected_running_image == V2
        assert _finish(db, item, running_image=V2).status == "succeeded"

    def test_an_agent_update_belongs_to_the_server_and_runs_alone(
        self, db: Session, server, env
    ) -> None:
        app = _start(db, _propose(db, env.id, "report"))
        proposal = self._update(db, server.id)
        assert proposal.target_id is None
        with pytest.raises(DeploymentInProgressError):
            _start(db, proposal)
        _finish(db, app, running_image=V1)
        with pytest.raises(SecondStepRequiredError):
            start_deployment(
                db,
                StartDeploymentCommand(
                    _cmd(), proposal.id, proposal.record_version, actor_ref="person"
                ),
            )
        item = _start(db, proposal)
        (order,) = pending_orders(db, server.id)
        document = order.as_mapping()
        assert (document["deployment_id"], document["environment"]) == ("", "")
        assert (document["image"], document["source_commit"]) == (V3, COMMIT)
        with pytest.raises(DeploymentInProgressError):
            _start(db, _propose(db, env.id, "report"))
        assert _finish(db, item, "went_back").status == "went_back"
        assert running_image(db, env.id) == V1
        assert _start(db, _propose(db, env.id, "report")).status == "ordered"

    def test_a_closed_app_is_named_as_nothing_serving(self, db: Session, env) -> None:
        _prepare(db, env.id, V2, closed=True)
        item = _start(db, _propose(db, env.id, "deploy", V2))
        stopped = _finish(db, item, "needs_choice", database_changed=True)
        assert running_image(db, env.id) is None
        again = _start(db, try_again(db, TryAgainCommand(_cmd(), env.id, "person")))
        (order,) = pending_orders(db, again.server_id)
        assert order.expected_running_image is None
        _finish(db, again, "needs_choice", database_changed=True, backup_ref="b-2")
        assert stopped.status == "needs_choice"
        back = _start(
            db,
            restore(
                db,
                RestoreCommand(
                    _cmd(), again.id, "erp-test", "person", "made-up reason"
                ),
            ),
        )
        assert back.expected_running_image is None
        _finish(db, back, running_image=V1, database_changed=True)
        assert running_image(db, env.id) == V1


class TestRules:
    def test_a_second_person_is_off_until_chosen(self, db: Session, env) -> None:
        assert env.second_person is False and env.confirm_minutes == 0
        assert _deploy(db, env.id, V2).status == "succeeded"

    def test_with_it_on_whoever_asked_may_not_give_the_go(
        self, db: Session, env
    ) -> None:
        _rules(db, env.id, second=True)
        _prepare(db, env.id, V2, closed=False)
        proposal = propose_deployment(
            db,
            ProposeDeploymentCommand(
                _cmd(),
                env.id,
                "deploy",
                V2,
                actor_ref=WHO["actor_ref"],
                source_commit=COMMIT,
            ),
        )
        with pytest.raises(SecondPersonRequiredError):
            _start(db, proposal)


class TestWithdraw:
    def test_until_the_server_has_it(self, db: Session, env) -> None:
        item = _start(db, _propose(db, env.id, "prepare", V2))
        command = DeploymentCommand(_cmd(), item.id, item.record_version, "person")
        assert withdraw_deployment(db, command).status == "cancelled"
        assert pending_orders(db, item.server_id) == ()
        item = _start(db, _propose(db, env.id, "prepare", V2))
        pending_orders(db, item.server_id)
        with pytest.raises(TransitionRefusedError, match="already has"):
            withdraw_deployment(
                db,
                DeploymentCommand(_cmd(), item.id, item.record_version, "person"),
            )


class TestConfirm:
    def test_the_order_carries_the_time_to_confirm(self, db: Session, env) -> None:
        _rules(db, env.id, minutes=10)
        _prepare(db, env.id, V2, closed=False)
        item = _start(db, _propose(db, env.id, "deploy", V2))
        (order,) = pending_orders(db, item.server_id)
        assert order.as_mapping()["confirm_seconds"] == 600

    def test_nobody_confirmed_so_it_went_back(self, db: Session, env) -> None:
        done = _waiting_deploy(db, env.id, V2)
        said = {
            "database_changed": True,
            "backup_ref": done.backup_ref,
            "running_image": V1,
        }
        after = _finish(db, done, "went_back", **said)
        assert after.status == "went_back"
        assert running_image(db, env.id) == V1

    def test_the_two_database_answers_must_agree(self, db: Session, env) -> None:
        item = _start(db, _propose(db, env.id, "prepare", V2))
        with pytest.raises(ReportRefusedError, match="disagree"):
            _finish(db, item, running_image=V1, database="cannot_tell")
