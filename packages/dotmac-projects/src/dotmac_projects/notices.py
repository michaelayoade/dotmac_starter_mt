"""A passed deadline is told, on the messages road (the ``notices`` extra).
Importing this module composes it: use ``module_with_notices`` in the app."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import Contribution
from dotmac_kernel.display import company_day
from dotmac_kernel.jobs import JobOutcome, JobSpec
from dotmac_kernel.message_texts import MESSAGE_TEXTS_POINT, MessageText
from dotmac_kernel.modules import ModulePlane
from dotmac_kernel.settings_resolver import resolve_value
from dotmac_template_studio import (
    NOTICE_POINT,
    NoticeType,
    raise_notice,
)
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from dotmac_projects.contracts import ProjectStatus, TaskStatus
from dotmac_projects.manifest import module
from dotmac_projects.models import Project, ProjectTask
from dotmac_projects.settings import DEADLINE_DAYS, TELL_DEADLINES

LATE: Final = NoticeType(
    code="projects.deadline_passed",
    label="A deadline has passed",
    variables=("what", "day"),
    audiences=("staff",),
    outside=(),
    channels=("email",),
    sample={"what": "Pack the store", "day": "05 January 2027"},
)
_TEXT: Final = MessageText(
    LATE.code,
    "{what} is past its deadline",
    "{what} was due on {day} and is not finished.",
)


def _setting(db: Session, tenant_id: UUID, spec: Any) -> Any:
    return resolve_value(db, spec.domain, spec.key, tenant_id=tenant_id)


_OVER: Final = (ProjectStatus.COMPLETED.value, ProjectStatus.CANCELED.value)


def late_of(tenant_id: UUID, model: Any, since: datetime, now: datetime) -> Any:
    """What is late. A task of a project that is finished, cancelled or taken
    away is not, though it was never closed itself."""
    closed = (
        (TaskStatus.DONE.value, TaskStatus.CANCELED.value)
        if model is ProjectTask
        else _OVER
    )
    query = select(model).where(
        model.tenant_id == tenant_id,
        model.is_active.is_(True),
        model.status.not_in(closed),
        model.due_at < now,
        model.due_at >= since,
    )
    if model is not ProjectTask:
        return query
    running = select(Project.id).where(
        Project.tenant_id == tenant_id,
        Project.is_active.is_(True),
        Project.status.not_in(_OVER),
    )
    return query.where(
        or_(ProjectTask.project_id.is_(None), ProjectTask.project_id.in_(running))
    )


def _late(db: Session, tenant_id: UUID, model: Any, since: datetime, now: datetime):
    return db.scalars(late_of(tenant_id, model, since, now)).all()


def tell_late(db: Session, tenant_id: UUID, now: datetime) -> int:
    """Once for each deadline: moved, it may be told of the new one."""
    if _setting(db, tenant_id, TELL_DEADLINES) not in (True, "true", "1"):
        return 0
    since = now - timedelta(days=int(str(_setting(db, tenant_id, DEADLINE_DAYS))))
    told = 0
    for kind, model in (("task", ProjectTask), ("project", Project)):
        for row in _late(db, tenant_id, model, since, now):
            if kind == "task":
                person = row.assignee_id
                if person is None:
                    project = db.get(Project, row.project_id)
                    person = None if project is None else project.owner_id
                name = row.title
            else:
                person, name = row.owner_id, row.name
            if person is None:
                continue
            raise_notice(
                db,
                tenant_id,
                LATE,
                key=f"{LATE.code}:{kind}:{row.id}:{row.due_at.isoformat()}",
                values={
                    "what": name,
                    "day": f"{company_day(db, tenant_id, row.due_at):%d %B %Y}",
                },
                audiences={"staff": [person]},
                about=(kind, row.id),
            )
            told += 1
    return told


def tell_deadlines(sessions: Any, scope: object, context: Any) -> JobOutcome:
    if context.tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    with sessions.transaction() as db:
        told = tell_late(db, context.tenant_id, datetime.now(UTC))
    return JobOutcome(counters={"late": told})


module_with_notices = replace(
    module,
    dependencies=(*module.dependencies, "template_studio"),
    contributions=(
        *module.contributions,
        Contribution(NOTICE_POINT, LATE),
        Contribution(MESSAGE_TEXTS_POINT, _TEXT),
    ),
    jobs=(
        *module.jobs,
        JobSpec(
            code="tell_deadlines",
            handler="dotmac_projects.notices:tell_deadlines",
            plane=ModulePlane.TENANT,
            interval_seconds=3600,
            mode="own_session",
            description="Tell of a task or project past its deadline, once.",
        ),
    ),
)

__all__ = ["LATE", "late_of", "module_with_notices", "tell_deadlines", "tell_late"]
