"""From a sold line to a started service: what each step does once, and what it
refuses."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from types import SimpleNamespace

import dotmac_customers.models  # noqa: F401  the table a service points to
import pytest
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_projects import finishing
from dotmac_projects.contracts import TaskStatus
from dotmac_projects.models import Project, ProjectTask, ProjectTaskDependency
from dotmac_sales.handover import installs, unchosen
from dotmac_services import events, models, ports, running
from dotmac_services.contracts import SubscriptionFacts
from dotmac_work_orders import records as visit_records
from dotmac_work_orders import sold as visit_sold
from dotmac_work_orders.definitions import Status
from dotmac_work_orders.models import WorkOrder
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

TENANT = uuid.uuid4()
LINE = uuid.uuid4()
NOW = datetime(2026, 12, 1, tzinfo=UTC)


@pytest.fixture
def db(monkeypatch: pytest.MonkeyPatch) -> Iterator[Session]:
    monkeypatch.setattr(running, "resolve_value", lambda *a, **k: "")
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={
            "schema_translate_map": {
                "mod_services": None,
                "mod_customers": None,
                "mod_projects": None,
                "mod_workorders": None,
            }
        },
    )
    Tenant.__table__.create(engine)
    Party.__table__.create(engine)
    for name in models.TENANT_TABLES:
        models.metadata_table(name).create(engine)
    for model in (Project, ProjectTask, ProjectTaskDependency, WorkOrder):
        model.__table__.create(engine)
    with Session(engine) as session:
        session.add(Tenant(id=TENANT, slug="a", name="A"))
        session.flush()
        yield session
    ports.bind_subscriptions(None)
    engine.dispose()


def _event(**payload: object) -> SimpleNamespace:
    return SimpleNamespace(tenant_id=TENANT, payload=payload)


# ── step 1: what an installation belongs to ─────────────────────────────────


def _line(position: int, kind: str, for_line: int | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        position=position, line_kind=kind, for_line=for_line, status="open"
    )


def test_an_installation_belongs_to_the_only_plan() -> None:
    plan, install = _line(1, "running_service"), _line(2, "installation")
    assert installs([plan, install], install) is plan
    assert unchosen([plan, install]) == []


def test_with_two_plans_nothing_is_guessed_until_it_is_named() -> None:
    first, second = _line(1, "running_service"), _line(2, "running_service")
    install = _line(3, "installation")
    lines = [first, second, install]
    assert installs(lines, install) is None
    assert unchosen(lines) == [3]
    install.for_line = 2
    assert installs(lines, install) is second
    assert unchosen(lines) == []


def test_a_named_line_that_is_no_plan_is_not_used() -> None:
    plan, install = _line(1, "running_service"), _line(2, "installation", 2)
    assert installs([plan, install], install) is None


# ── steps 4 to 6: the visit ─────────────────────────────────────────────────


def test_a_step_asks_for_its_visit_once(db: Session) -> None:
    said = _event(
        task_id=str(uuid.uuid4()),
        project_id=str(uuid.uuid4()),
        title="Install",
        order_line_id=str(LINE),
    )
    visit_records.visit_asked(said, db)
    visit_records.visit_asked(said, db)
    visits = db.scalars(select(WorkOrder)).all()
    assert [(v.status, v.sold_line_id) for v in visits] == [(Status.DRAFT.value, LINE)]


def test_a_visit_is_finished_from_running_only() -> None:
    done = next(
        step for step in WorkOrder.__kind__.lifecycle.actions if step.code == "complete"
    )
    assert tuple(done.from_states) == ("in_progress",)


def test_a_cancelled_line_lets_a_draft_go_but_not_planned_work(db: Session) -> None:
    visit_records.visit_asked(
        _event(
            task_id=str(uuid.uuid4()),
            project_id=str(uuid.uuid4()),
            order_line_id=str(LINE),
        ),
        db,
    )
    visit = db.scalars(select(WorkOrder)).one()
    road = visit_sold.SoldLines()
    assert road.started(db, TENANT, LINE) is False
    visit.status = Status.SCHEDULED.value
    db.flush()
    assert road.started(db, TENANT, LINE) is True
    visit_sold.line_cancelled(_event(line_id=str(LINE)), db)
    assert visit.status == Status.SCHEDULED.value
    assert visit.order_cancelled_at is not None


# ── step 7: the step is done ────────────────────────────────────────────────


def _task(db: Session, **given: object) -> ProjectTask:
    project = Project(
        id=uuid.uuid4(),
        tenant_id=TENANT,
        code=uuid.uuid4().hex[:8],
        name="Install",
        status="planned",
        priority="normal",
        order_line_id=LINE,
    )
    db.add(project)
    db.flush()
    task = ProjectTask(
        id=uuid.uuid4(),
        tenant_id=TENANT,
        project_id=project.id,
        title="Install",
        status=TaskStatus.TODO.value,
        priority="normal",
        starts_service=True,
        **given,
    )
    db.add(task)
    db.flush()
    return task


@pytest.fixture
def said(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    heard: list[dict] = []
    monkeypatch.setattr(finishing, "resolve", lambda *a, **k: True)
    # nobody to ask about the visit: the events' own moments count
    monkeypatch.setattr(finishing, "partner", lambda point: None)
    monkeypatch.setattr(
        finishing,
        "enqueue_event",
        stand_in(finishing.enqueue_event, lambda db, **k: heard.append(k)),
    )
    return heard


def test_a_visit_done_twice_installs_once(db: Session, said: list[dict]) -> None:
    task = _task(db)
    done = _event(visit_id=str(uuid.uuid4()), task_id=str(task.id))
    finishing.visit_done(done, db)
    finishing.visit_done(done, db)
    assert task.status == TaskStatus.DONE.value
    assert [e["payload"]["order_line_id"] for e in said] == [str(LINE)]


def test_a_step_that_waits_is_left_for_a_person(db: Session, said: list[dict]) -> None:
    first = _task(db)
    second = ProjectTask(
        id=uuid.uuid4(),
        tenant_id=TENANT,
        project_id=first.project_id,
        title="Test",
        status=TaskStatus.TODO.value,
        priority="normal",
    )
    db.add(second)
    db.flush()
    db.add(
        ProjectTaskDependency(
            tenant_id=TENANT,
            project_id=first.project_id,
            task_id=first.id,
            depends_on_task_id=second.id,
            dependency_type="finish_to_start",
            lag_days=0,
        )
    )
    db.flush()
    finishing.visit_done(_event(task_id=str(first.id)), db)
    assert first.status == TaskStatus.TODO.value
    assert said == []


# ── steps 8 and 9: installed, and started only with a running subscription ──


class _Subscriptions:
    def __init__(self, status: str) -> None:
        self.status = status

    def facts(self, db, tenant_id, subscription_id):
        return SubscriptionFacts(
            subscription_id=subscription_id,
            customer_id=uuid.uuid4(),
            status=self.status,
            causes=frozenset(),
            billing_account_id=None,
            specification_ref="plan",
            label="Home",
        )


def test_an_installed_service_does_not_start_on_a_waiting_subscription(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    subscription = uuid.uuid4()
    ports.bind_subscriptions(_Subscriptions("waiting"))
    monkeypatch.setattr(ports, "service_of_line", lambda db, tenant, line: subscription)
    monkeypatch.setattr(ports, "starter", lambda: None)
    events.project_installation_ready(_event(order_line_id=str(LINE)), db)
    row = db.scalars(select(models.ServiceInstance)).one()
    assert row.installed_at is not None
    assert row.activated_at is None


def test_a_line_that_names_no_service_installs_nothing(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ports, "service_of_line", lambda db, tenant, line: None)
    events.project_installation_ready(_event(order_line_id=str(LINE)), db)
    assert db.scalars(select(models.ServiceInstance)).all() == []
