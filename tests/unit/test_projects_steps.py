"""Who a template step goes to, and the document it collects. Not yet run."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from dotmac_kernel.models import Party, PartyRoleGrant, PartyType, Role, Tenant
from dotmac_projects import TaskStatus, models
from dotmac_projects import steps as rules
from dotmac_projects.contracts import Doer, TaskDocuments
from dotmac_projects.service import (
    DocumentMissing,
    instantiate_template,
    transition_task_status,
)
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

TENANT = uuid.uuid4()
LEAD = uuid.uuid4()
NEWCOMER = uuid.uuid4()
NOW = datetime(2026, 12, 19, 9, 0, tzinfo=UTC)


@pytest.fixture
def db() -> Iterator[Session]:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_projects": None}},
    )
    for model in (Tenant, Party, Role, PartyRoleGrant, *models.TENANT_MODELS):
        model.__table__.create(engine)
    with Session(engine) as session:
        session.add(Tenant(id=TENANT, slug="alpha", name="Alpha"))
        session.flush()
        yield session
    engine.dispose()


def _holder(db: Session, role: str) -> uuid.UUID:
    party = Party(
        tenant_id=TENANT,
        party_type=PartyType.person,
        display_name="Example Holder",
        is_active=True,
    )
    held = Role(tenant_id=TENANT, slug=role, name=role.title())
    db.add_all([party, held])
    db.flush()
    db.add(PartyRoleGrant(tenant_id=TENANT, party_id=party.id, role_id=held.id))
    db.flush()
    return party.id


def _start(
    db: Session,
    *,
    lead: uuid.UUID | None = LEAD,
    about: uuid.UUID | None = NEWCOMER,
    **step: object,
):
    template = models.ProjectTemplate(
        tenant_id=TENANT, code="joining", name="Joining", is_active=True
    )
    db.add(template)
    db.flush()
    db.add(
        models.ProjectTemplateTask(
            tenant_id=TENANT,
            template_id=template.id,
            key="one",
            title="One",
            status="todo",
            priority="normal",
            sort_order=0,
            effort_hours=0,
            is_active=True,
            **step,
        )
    )
    project = models.Project(
        tenant_id=TENANT,
        code="p",
        name="Joining: Example",
        status="planned",
        priority="normal",
        is_active=True,
        owner_id=lead,
        about_id=about,
        template_id=template.id,
    )
    db.add(project)
    db.flush()
    return instantiate_template(
        db,
        tenant_id=TENANT,
        project_id=project.id,
        template_id=template.id,
        starts_at=NOW,
    )[0]


def test_the_holder_of_the_role_gets_the_step(db: Session) -> None:
    holder = _holder(db, "stores")
    task = _start(db, doer=Doer.ROLE.value, doer_role="Stores")
    assert task.assignee_id == holder
    assert task.given_because is None


def test_a_role_nobody_holds_goes_to_the_manager_and_says_so(db: Session) -> None:
    task = _start(db, doer=Doer.ROLE.value, doer_role="stores")
    assert task.assignee_id == LEAD
    assert task.given_because == "Nobody holds the role stores. The manager has it."


def test_the_manager_and_the_person(db: Session) -> None:
    assert _start(db, doer=Doer.PERSON.value).assignee_id == NEWCOMER


def test_a_list_about_nobody_with_no_manager_is_nobodys(db: Session) -> None:
    task = _start(db, doer=Doer.PERSON.value, lead=None, about=None)
    assert task.assignee_id is None
    assert "nobody has it" in str(task.given_because)


def _finish(db: Session, task: models.ProjectTask) -> None:
    transition_task_status(
        db,
        tenant_id=TENANT,
        task_id=task.id,
        expected=TaskStatus.TODO,
        requested=TaskStatus.DONE,
        occurred_at=NOW,
    )


def test_a_step_with_a_document_is_not_done_without_it(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = _start(db, document="Signed contract")
    held: set[uuid.UUID] = set()
    kept = TaskDocuments("t", lambda _db, _tenant, task_id: task_id in held)
    monkeypatch.setattr(rules, "active_contributions", lambda _point: (kept,))
    with pytest.raises(DocumentMissing, match="Signed contract"):
        _finish(db, task)
    held.add(task.id)
    _finish(db, task)
    stored = db.scalar(select(models.ProjectTask.status))
    assert stored == TaskStatus.DONE.value


def test_without_files_the_document_cannot_be_collected(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = _start(db, document="Signed contract")
    monkeypatch.setattr(rules, "active_contributions", lambda _point: ())
    with pytest.raises(DocumentMissing, match="files are not set up"):
        _finish(db, task)


def test_an_optional_document_does_not_hold_the_step(db: Session) -> None:
    _finish(db, _start(db, document="Photo", document_optional=True))
