"""Who sees the list of somebody leaving (D-1694). Written new, not run."""

from __future__ import annotations

import secrets
import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, date

import pytest
from dotmac_kernel.config import settings
from dotmac_kernel.datasets import Viewer
from dotmac_kernel.models import Tenant
from dotmac_kernel.settings_models import DomainSetting
from dotmac_people.models import Employee
from dotmac_projects import (
    create_project,
    create_task,
    found,
    models,
    project_share,
)
from dotmac_projects.contracts import ProjectCreate, TaskCreate
from dotmac_projects.manifest import module
from dotmac_projects.records import END_RIGHT, seen_projects, seen_tasks
from dotmac_projects.staff_steps import _LeavingDays
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

TENANT = uuid.uuid4()
LEAVER, LEAD, MEMBER, HOLDER, PLANNER = (uuid.uuid4() for _ in range(5))


@pytest.fixture
def db(monkeypatch: pytest.MonkeyPatch) -> Iterator[Session]:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={
            "schema_translate_map": {"mod_projects": None, "mod_people": None}
        },
    )
    DomainSetting.__table__.create(engine)  # the company's zone
    # SQLite has no now() as a column default
    stamped = models.ProjectShare.__table__.c.updated_at.server_default
    monkeypatch.setattr(stamped, "arg", text("CURRENT_TIMESTAMP"))
    # the reader signs its cursors, and refuses without a secret
    monkeypatch.setattr(settings, "session_hash_secret", secrets.token_urlsafe(48))
    for model in (Tenant, Employee, *models.TENANT_MODELS):
        model.__table__.create(engine)
    with Session(engine) as session:
        session.add(Tenant(id=TENANT, slug="alpha", name="Alpha"))
        session.flush()
        yield session
    engine.dispose()


def _made(db: Session, code: str, about: uuid.UUID | None) -> uuid.UUID:
    project = create_project(
        db,
        tenant_id=TENANT,
        command=ProjectCreate(code=code, name=f"Project {code}"),
    )
    project.about_id, project.owner_id = about, LEAD
    task = create_task(
        db, tenant_id=TENANT, command=TaskCreate(project_id=project.id, title=code)
    )
    task.assignee_id = HOLDER
    db.add(
        models.ProjectMember(tenant_id=TENANT, project_id=project.id, person_id=MEMBER)
    )
    db.flush()
    return project.id


def _sees(person: uuid.UUID, *rights: str) -> Viewer:
    return Viewer(person_id=person, holds=rights.__contains__, audience="staff")


def _projects(db: Session, viewer: Viewer) -> set[uuid.UUID]:
    return set(db.scalars(select(models.Project.id).where(seen_projects(viewer))))


def _tasks_of(db: Session, viewer: Viewer) -> set[uuid.UUID]:
    return set(
        db.scalars(select(models.ProjectTask.project_id).where(seen_tasks(viewer)))
    )


def test_a_leaving_list_is_for_those_with_a_part_in_it(db: Session) -> None:
    leaving = _made(db, "leaving-1", LEAVER)
    joining = _made(db, "joining-1", LEAVER)
    plain = _made(db, "leaving-by-hand", None)
    every = {leaving, joining, plain}

    # a right to read all projects is not a part in the list
    outsider = _sees(PLANNER, "projects.project.read")
    assert _projects(db, outsider) == {joining, plain}
    assert _tasks_of(db, outsider) == {joining, plain}
    for who in (LEAD, MEMBER, HOLDER):
        assert _projects(db, _sees(who)) == every
        assert _tasks_of(db, _sees(who)) == every
    assert _projects(db, _sees(PLANNER, END_RIGHT)) == every
    assert _tasks_of(db, _sees(PLANNER, END_RIGHT)) == every


@pytest.mark.parametrize(
    "code",
    [
        "projects.project",
        "projects.task",
        "projects.time",
        "projects.task_dependency",
    ],
)
def test_the_list_and_its_records_carry_the_condition(code: str) -> None:
    data = next(one for one in module.datasets if one.code == code)
    barred: Callable[..., object] | None = data.reader.barred  # type: ignore[attr-defined]
    assert barred is not None


def test_the_list_says_the_day_to_those_with_a_part_and_after_a_move(
    db: Session,
) -> None:
    leaving = _made(db, "leaving-1", LEAVER)
    employee = Employee(
        tenant_id=TENANT,
        party_id=LEAVER,
        employee_code="e-1",
        employee_name="Ada",
        date_of_joining=date(2026, 1, 1),
        date_of_leaving=date(2026, 7, 31),
    )
    db.add(employee)
    db.flush()

    def said(viewer: Viewer) -> dict[uuid.UUID, date]:
        return _LeavingDays().days(db, TENANT, viewer, [leaving])

    for who in (LEAD, MEMBER, HOLDER):
        assert said(_sees(who)) == {leaving: date(2026, 7, 31)}
    assert said(_sees(PLANNER, END_RIGHT)) == {}
    assert said(_sees(PLANNER, "people.last_day.read")) != {}
    employee.date_of_leaving = date(2026, 8, 14)
    db.flush()
    assert said(_sees(LEAD)) == {leaving: date(2026, 8, 14)}


def test_another_application_is_told_nothing_of_a_leaving_list(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(project_share, "company_zone", lambda *_: UTC)
    monkeypatch.setattr(project_share, "matched", lambda *_: set())
    ordinary = _made(db, "site-1", None)
    leaving = _made(db, "leaving-1", LEAVER)
    # as it stands where the list was told before the rule
    db.add(
        models.ProjectShare(
            id=leaving,
            tenant_id=TENANT,
            number="leaving-1",
            name="Project leaving-1",
            status="open",
        )
    )
    db.flush()
    assert project_share.refresh(db, TENANT) == 1
    told = db.get(models.ProjectShare, leaving)
    assert told is not None and told.deleted_at is not None
    assert db.get(models.ProjectShare, ordinary).deleted_at is None

    task = found.other_work.findable()["task"]
    titles = db.scalars(
        select(models.ProjectTask.title).where(*task.live(models.ProjectTask))
    ).all()
    assert titles == ["site-1"]
