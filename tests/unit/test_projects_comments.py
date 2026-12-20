"""Service rules for project and task comments (dotmac-projects a2).

SQLite, no RLS, no triggers and no row locks: these tests prove the service's own
decisions.  The database rules (trigger, grants, tenant isolation, composite keys,
locks) are proven on PostgreSQL in ``tests/test_projects_comments_pg.py``.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from dotmac_kernel.models import Tenant
from dotmac_projects import (
    COMMENT_ERASE_PERMISSION,
    CommentAlreadyWithdrawn,
    CommentCreate,
    CommentNotFound,
    CommentPermissionDenied,
    ProjectCreate,
    ProjectNotFound,
    TaskCreate,
    add_comment,
    create_project,
    create_task,
    list_comments,
    models,
    withdraw_comment,
)
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

TENANT_A = uuid.uuid4()
TENANT_B = uuid.uuid4()
AUTHOR = uuid.uuid4()
ACTOR = uuid.uuid4()
NOW = datetime(2026, 12, 19, 9, 0, tzinfo=UTC)


class _Reader:
    """Answers the permission question; records what it was asked."""

    def __init__(self, allowed: bool) -> None:
        self.allowed = allowed
        self.asked: list[tuple[uuid.UUID, str, str]] = []

    def holds(self, *, tenant_id: uuid.UUID, actor_ref: str, code: str) -> bool:
        self.asked.append((tenant_id, actor_ref, code))
        return self.allowed


ALLOW = _Reader(True)


@pytest.fixture
def db() -> Iterator[Session]:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_projects": None}},
    )
    Tenant.__table__.create(engine)
    for model in models.TENANT_MODELS:
        model.__table__.create(engine)
    with Session(engine) as session:
        session.add_all(
            [
                Tenant(id=TENANT_A, slug="alpha", name="Alpha"),
                Tenant(id=TENANT_B, slug="bravo", name="Bravo"),
            ]
        )
        session.flush()
        yield session
    engine.dispose()


def _project(db: Session, tenant: uuid.UUID = TENANT_A, code: str = "P-1"):
    return create_project(
        db, tenant_id=tenant, command=ProjectCreate(code=code, name="Example")
    )


def _comment(db: Session, project_id: uuid.UUID, body: str = "hello", **kw):
    command = CommentCreate(
        project_id=project_id,
        body=body,
        is_internal=kw.pop("is_internal", False),
        author_id=kw.pop("author_id", AUTHOR),
        task_id=kw.pop("task_id", None),
    )
    return add_comment(db, tenant_id=kw.pop("tenant", TENANT_A), command=command)


def test_the_flag_and_author_have_no_default() -> None:
    with pytest.raises(TypeError):
        CommentCreate(project_id=uuid.uuid4(), body="x")  # type: ignore[call-arg]


def test_a_project_comment_is_stored_and_returned_as_a_record(db: Session) -> None:
    project = _project(db)
    record = _comment(db, project.id, body="  keeps  its   spacing ")
    assert record.body == "  keeps  its   spacing "
    assert (record.project_id, record.task_id) == (project.id, None)
    assert record.author_id == AUTHOR and record.is_internal is False
    assert record.created_at.tzinfo is not None
    assert record.withdrawn_at is None and record.withdrawn_by_id is None


@pytest.mark.parametrize("body", ["", "   ", "\t\n", "\u00a0\u3000"])
def test_a_blank_body_is_refused(db: Session, body: str) -> None:
    project = _project(db)
    with pytest.raises(ValueError, match="blank"):
        _comment(db, project.id, body=body)


def test_a_body_with_a_nul_character_is_refused_without_echoing_it(
    db: Session,
) -> None:
    project = _project(db)
    with pytest.raises(ValueError) as refused:
        _comment(db, project.id, body="private\x00text")
    assert "private" not in str(refused.value)


def test_a_task_comment_keeps_the_project_and_a_foreign_task_is_refused(
    db: Session,
) -> None:
    project, other = _project(db), _project(db, code="P-2")
    task = create_task(
        db,
        tenant_id=TENANT_A,
        command=TaskCreate(project_id=project.id, title="Task"),
    )
    record = _comment(db, project.id, task_id=task.id)
    assert (record.project_id, record.task_id) == (project.id, task.id)
    with pytest.raises(ProjectNotFound):
        _comment(db, other.id, task_id=task.id)


def test_an_inactive_project_or_task_is_refused_but_a_completed_project_is_not(
    db: Session,
) -> None:
    project = _project(db)
    task = create_task(
        db,
        tenant_id=TENANT_A,
        command=TaskCreate(project_id=project.id, title="Task"),
    )
    project.status = "completed"
    db.flush()
    assert _comment(db, project.id).body == "hello"
    task.is_active = False
    db.flush()
    with pytest.raises(ProjectNotFound):
        _comment(db, project.id, task_id=task.id)
    project.is_active = False
    db.flush()
    with pytest.raises(ProjectNotFound):
        _comment(db, project.id)


def test_another_tenant_cannot_reach_the_project(db: Session) -> None:
    project = _project(db)
    with pytest.raises(ProjectNotFound):
        _comment(db, project.id, tenant=TENANT_B)


def test_the_service_never_commits_and_does_not_let_a_caller_set_the_date() -> None:
    import inspect

    from dotmac_projects import service

    assert "created_at" not in inspect.signature(service.add_comment).parameters
    assert "created_at" not in CommentCreate.__dataclass_fields__


def test_withdrawing_hides_the_text_and_names_the_actor(db: Session) -> None:
    project = _project(db)
    record = _comment(db, project.id)
    withdrawn = withdraw_comment(
        db, tenant_id=TENANT_A, comment_id=record.id, actor_id=ACTOR, occurred_at=NOW
    )
    assert withdrawn.body is None
    assert (withdrawn.withdrawn_at, withdrawn.withdrawn_by_id) == (NOW, ACTOR)
    stored = db.scalar(select(models.ProjectComment))
    assert stored is not None and stored.body == "hello"  # hidden, not erased


def test_a_second_withdrawal_loses_and_the_first_actor_stays(db: Session) -> None:
    project = _project(db)
    record = _comment(db, project.id)
    withdraw_comment(
        db, tenant_id=TENANT_A, comment_id=record.id, actor_id=ACTOR, occurred_at=NOW
    )
    with pytest.raises(CommentAlreadyWithdrawn):
        withdraw_comment(
            db,
            tenant_id=TENANT_A,
            comment_id=record.id,
            actor_id=uuid.uuid4(),
            occurred_at=NOW + timedelta(hours=1),
        )
    stored = db.scalar(select(models.ProjectComment))
    assert stored is not None and stored.withdrawn_by_id == ACTOR


def test_erase_blanks_the_text_once_and_can_follow_the_withdrawal(db: Session) -> None:
    project = _project(db)
    first = _comment(db, project.id)
    second = _comment(db, project.id, body="other")
    withdraw_comment(
        db,
        tenant_id=TENANT_A,
        comment_id=first.id,
        actor_id=ACTOR,
        occurred_at=NOW,
        erase=True,
        permissions=ALLOW,
    )
    withdraw_comment(
        db, tenant_id=TENANT_A, comment_id=second.id, actor_id=ACTOR, occurred_at=NOW
    )
    later = withdraw_comment(
        db,
        tenant_id=TENANT_A,
        comment_id=second.id,
        actor_id=uuid.uuid4(),
        occurred_at=NOW + timedelta(days=1),
        erase=True,
        permissions=ALLOW,
    )
    assert later.withdrawn_by_id == ACTOR and later.withdrawn_at == NOW
    rows = db.scalars(select(models.ProjectComment)).all()
    assert all(row.body is None for row in rows)
    with pytest.raises(CommentAlreadyWithdrawn):
        withdraw_comment(
            db,
            tenant_id=TENANT_A,
            comment_id=second.id,
            actor_id=ACTOR,
            occurred_at=NOW,
            erase=True,
            permissions=ALLOW,
        )


def test_withdraw_refuses_another_tenant_an_unknown_id_and_a_naive_time(
    db: Session,
) -> None:
    project = _project(db)
    record = _comment(db, project.id)
    for tenant, comment_id in ((TENANT_B, record.id), (TENANT_A, uuid.uuid4())):
        with pytest.raises(CommentNotFound):
            withdraw_comment(
                db,
                tenant_id=tenant,
                comment_id=comment_id,
                actor_id=ACTOR,
                occurred_at=NOW,
            )
    with pytest.raises(ValueError, match="timezone"):
        withdraw_comment(
            db,
            tenant_id=TENANT_A,
            comment_id=record.id,
            actor_id=ACTOR,
            occurred_at=NOW.replace(tzinfo=None),
        )


def test_the_list_is_oldest_first_pages_and_hides_internal_text_on_request(
    db: Session,
) -> None:
    project = _project(db)
    task = create_task(
        db,
        tenant_id=TENANT_A,
        command=TaskCreate(project_id=project.id, title="Task"),
    )
    base = datetime(2026, 1, 1, tzinfo=UTC)
    for index in range(5):
        row = models.ProjectComment(
            tenant_id=TENANT_A,
            project_id=project.id,
            task_id=None,
            body=f"c{index}",
            is_internal=index % 2 == 1,
            author_id=None,
            created_at=base + timedelta(minutes=index),
        )
        db.add(row)
    _comment(db, project.id, task_id=task.id, body="on the task")
    db.flush()

    everything = list_comments(
        db,
        tenant_id=TENANT_A,
        project_id=project.id,
        task_id=None,
        include_internal=True,
    )
    assert [item.body for item in everything.items] == [f"c{i}" for i in range(5)]
    assert everything.next_after is None

    public = list_comments(
        db,
        tenant_id=TENANT_A,
        project_id=project.id,
        task_id=None,
        include_internal=False,
    )
    assert [item.body for item in public.items] == ["c0", "c2", "c4"]
    assert not any(item.is_internal for item in public.items)

    first = list_comments(
        db,
        tenant_id=TENANT_A,
        project_id=project.id,
        task_id=None,
        include_internal=True,
        limit=2,
    )
    assert [item.body for item in first.items] == ["c0", "c1"]
    assert first.next_after is not None
    rest = list_comments(
        db,
        tenant_id=TENANT_A,
        project_id=project.id,
        task_id=None,
        include_internal=True,
        limit=10,
        after=first.next_after,
    )
    assert [item.body for item in rest.items] == ["c2", "c3", "c4"]

    on_task = list_comments(
        db,
        tenant_id=TENANT_A,
        project_id=project.id,
        task_id=task.id,
        include_internal=True,
    )
    assert [item.body for item in on_task.items] == ["on the task"]


def test_the_list_shows_a_withdrawn_line_without_text_and_validates_the_limit(
    db: Session,
) -> None:
    project = _project(db)
    record = _comment(db, project.id)
    withdraw_comment(
        db, tenant_id=TENANT_A, comment_id=record.id, actor_id=ACTOR, occurred_at=NOW
    )
    page = list_comments(
        db,
        tenant_id=TENANT_A,
        project_id=project.id,
        task_id=None,
        include_internal=True,
    )
    assert len(page.items) == 1
    assert page.items[0].body is None and page.items[0].withdrawn_by_id == ACTOR
    for bad in (0, 501, -1):
        with pytest.raises(ValueError):
            list_comments(
                db,
                tenant_id=TENANT_A,
                project_id=project.id,
                task_id=None,
                include_internal=True,
                limit=bad,
            )
    assert (
        list_comments(
            db,
            tenant_id=TENANT_B,
            project_id=project.id,
            task_id=None,
            include_internal=True,
        ).items
        == ()
    )


def test_erase_needs_a_reader_and_the_permission_and_refuses_before_any_write(
    db: Session,
) -> None:
    project = _project(db)
    record = _comment(db, project.id)
    denied = _Reader(False)
    for reader in (None, denied):
        with pytest.raises(CommentPermissionDenied):
            withdraw_comment(
                db,
                tenant_id=TENANT_A,
                comment_id=record.id,
                actor_id=ACTOR,
                occurred_at=NOW,
                erase=True,
                permissions=reader,
            )
    stored = db.scalar(select(models.ProjectComment))
    assert stored is not None
    assert (stored.withdrawn_at, stored.withdrawn_by_id, stored.body) == (
        None,
        None,
        "hello",
    )
    assert denied.asked == [(TENANT_A, str(ACTOR), COMMENT_ERASE_PERMISSION)]


def test_erase_with_the_permission_asks_for_the_declared_code(db: Session) -> None:
    project = _project(db)
    record = _comment(db, project.id)
    reader = _Reader(True)
    done = withdraw_comment(
        db,
        tenant_id=TENANT_A,
        comment_id=record.id,
        actor_id=ACTOR,
        occurred_at=NOW,
        erase=True,
        permissions=reader,
    )
    assert done.withdrawn_by_id == ACTOR
    stored = db.scalar(select(models.ProjectComment))
    assert stored is not None and stored.body is None
    assert reader.asked == [(TENANT_A, str(ACTOR), "projects.comment.erase")]


def test_a_plain_withdrawal_needs_no_reader(db: Session) -> None:
    project = _project(db)
    record = _comment(db, project.id)
    done = withdraw_comment(
        db, tenant_id=TENANT_A, comment_id=record.id, actor_id=ACTOR, occurred_at=NOW
    )
    assert done.withdrawn_at == NOW


@pytest.mark.parametrize("flag", ["false", "true", 1, 0, None])
def test_list_refuses_a_non_boolean_include_internal(db: Session, flag: object) -> None:
    project = _project(db)
    _comment(db, project.id, is_internal=True)
    with pytest.raises(TypeError):
        list_comments(
            db,
            tenant_id=TENANT_A,
            project_id=project.id,
            task_id=None,
            include_internal=flag,  # type: ignore[arg-type]
        )
