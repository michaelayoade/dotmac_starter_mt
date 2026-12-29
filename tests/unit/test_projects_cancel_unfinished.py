"""A list another module made and takes back: what is left is cancelled by the
declared steps. Written new, not run."""

from __future__ import annotations

import uuid
from collections.abc import Iterator

import pytest
from dotmac_kernel.audit_record import StatusByAction, _steps_by_action, acting
from dotmac_kernel.models import Tenant
from dotmac_projects import create_project, create_task, models
from dotmac_projects.contracts import ProjectCreate, TaskCreate
from dotmac_projects.manifest import module
from dotmac_projects.service import cancel_rest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

TENANT = uuid.uuid4()
#: any open command of the asking module: its tables are not projects'
THEIRS = [Tenant.__table__]
ALL = [models.Project.__table__, models.ProjectTask.__table__]


@pytest.fixture
def db() -> Iterator[Session]:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_projects": None}},
    )
    for model in (Tenant, *models.TENANT_MODELS):
        model.__table__.create(engine)
    with Session(engine) as session:
        session.add(Tenant(id=TENANT, slug="alpha", name="Alpha"))
        session.flush()
        yield session
    engine.dispose()


def _list(
    db: Session, tenant_id: uuid.UUID = TENANT
) -> tuple[models.Project, list[models.ProjectTask]]:
    project = create_project(
        db,
        tenant_id=tenant_id,
        command=ProjectCreate(code="leaving-1", name="Leaving: Example"),
    )
    tasks = [
        create_task(
            db,
            tenant_id=tenant_id,
            command=TaskCreate(project_id=project.id, title=title),
        )
        for title in ("Left", "Done")
    ]
    # stand them where the case starts
    with _steps_by_action(ALL, ALL):
        project.status, tasks[1].status = "active", "done"
        db.flush()
    return project, tasks


def test_what_is_left_is_cancelled_and_what_was_done_stays(db: Session) -> None:
    project, (left, done) = _list(db)

    with _steps_by_action(THEIRS):
        cancel_rest(db, project)

    assert (project.status, project.is_active) == ("canceled", False)
    assert (left.status, done.status) == ("canceled", "done")


def test_a_list_switched_off_is_cancelled_too(db: Session) -> None:
    project, (left, _done) = _list(db)
    project.is_active = False
    db.flush()

    with _steps_by_action(THEIRS):
        cancel_rest(db, project)

    assert (project.status, left.status) == ("canceled", "canceled")


def test_a_cause_the_step_does_not_declare_moves_nothing(db: Session) -> None:
    project, _tasks = _list(db)

    with pytest.raises(StatusByAction):
        with acting(db, module, models.Project, "cancel", cause="not_declared"):
            project.status = "canceled"


def test_another_organisations_list_stays(db: Session) -> None:
    other = uuid.uuid4()
    db.add(Tenant(id=other, slug="beta", name="Beta"))
    db.flush()
    ours, _ = _list(db)
    theirs, (left, _done) = _list(db, other)

    with _steps_by_action(THEIRS):
        cancel_rest(db, ours)

    assert (theirs.status, left.status) == ("active", "todo")
