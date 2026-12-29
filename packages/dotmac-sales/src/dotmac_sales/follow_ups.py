"""A lead's follow-up is a task of Projects, for the lead's owner: one list of
what is to be done, not a second one here. Composed where Projects is."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.automation_port import About, Effect, EffectField, offer_effect
from dotmac_kernel.contributions import Contribution
from dotmac_kernel.dataset_query import (
    QueryJoin,
    company_today,
    company_zone_name,
    equals,
    field,
    protect,
    query_dataset,
)
from dotmac_kernel.datasets import ColumnType, Dataset, Use
from dotmac_kernel.deps import authorize_party
from dotmac_kernel.display import company_day, company_zone
from dotmac_kernel.doctype_resource import ActionRefused
from dotmac_kernel.lists import ListContext
from dotmac_kernel.measures import MEASURES_POINT, Measure
from dotmac_kernel.models import Party, Tenant
from dotmac_projects import TaskCreate, TaskStatus, create_task
from dotmac_projects.models import ProjectTask
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_sales import definitions, moments
from dotmac_sales.full import module
from dotmac_sales.measured import SEES_ALL
from dotmac_sales.models import Lead, LeadMoment

__all__ = ["module_with_follow_ups"]

_CLOSED = (TaskStatus.DONE.value, TaskStatus.CANCELED.value)


class _Tasks:
    def make(self, ctx: ListContext, lead: Lead, what: str, on: date) -> UUID:
        task = create_task(
            ctx.db,
            tenant_id=ctx.tenant_id,
            command=TaskCreate(
                project_id=None,
                title=f"{lead.subject_label}: {what}"[:200],
                description=f"Follow-up of the lead: {lead.title}",
                due_at=datetime.combine(
                    on, time(16), company_zone(ctx.db, ctx.tenant_id)
                ),
                created_by_id=ctx.actor.id,
                about=("lead", lead.id),
                assignee_id=lead.owner_id or ctx.actor.id,
            ),
        )
        return task.id

    def can_see(self, ctx: ListContext, person_id: UUID) -> bool:
        tenant = ctx.db.get(Tenant, ctx.tenant_id)
        person = ctx.db.get(Party, person_id)
        return (
            tenant is not None
            and person is not None
            and authorize_party(
                ctx.db, tenant=tenant, party=person, code="web.portal.staff.access"
            )
        )

    def state(
        self, db: Session, tenant_id: UUID, task_ids: Sequence[UUID]
    ) -> dict[UUID, tuple[str, bool, date | None, datetime | None]]:
        """``(words, still open, due day, done at)`` of each task."""
        if not task_ids:
            return {}
        rows = db.scalars(
            select(ProjectTask).where(
                ProjectTask.tenant_id == tenant_id, ProjectTask.id.in_(task_ids)
            )
        )
        found = {}
        for task in rows:
            due = company_day(db, tenant_id, task.due_at) if task.due_at else None
            open_ = task.status not in _CLOSED
            words = task.title if open_ else f"{task.title} ({task.status})"
            if open_ and due:
                words = f"{words}, due {due.isoformat()}"
            found[task.id] = (words, open_, due, task.completed_at)
        return found


definitions.FOLLOW_UPS[:] = [_Tasks()]

_CODE = "sales.follow_up"
_moment: Any = LeadMoment
_task: Any = ProjectTask
#: Empty until its day is over, unless it was done; a cancelled one counts never.
_IN_TIME: Any = sa.case(
    (_task.status == TaskStatus.CANCELED.value, sa.null()),
    (
        _task.completed_at.is_not(None),
        sa.func.date(sa.func.timezone(company_zone_name(), _task.completed_at))
        <= _moment.due_on,
    ),
    (
        _moment.due_on < company_today(),
        sa.false(),
    ),
    else_=sa.null(),
)


def _field(name: str, expression: Any, label: str, **more: Any) -> Any:
    more.setdefault("uses", Use.LIST)
    return field(name, expression, label, label_id=f"{_CODE}.{name}", **more)


FOLLOW_UPS_DUE: Dataset = query_dataset(
    code=_CODE,
    label="Follow-ups of leads",
    permission="sales.lead.read",
    model=_moment,
    organisation=_moment.tenant_id,
    key="id",
    sees_all=SEES_ALL,
    own=lambda viewer: _moment.person_id == viewer.person_id,
    period=_moment.due_on,
    joins=(
        QueryJoin(
            _task,
            sa.and_(_task.tenant_id == _moment.tenant_id, _task.id == _moment.about_id),
        ),
    ),
    fields=(
        _field("id", _moment.id, "Id"),
        _field("at", _moment.due_on, "Day it was due", type=ColumnType.DATE),
        _field("record_kind", sa.literal("lead", sa.String()), "Kind of record"),
        _field("record", _moment.lead_id, "Lead"),
        _field("person_id", _moment.person_id, "Who", uses=Use.LIST | Use.FILTER),
        _field("step", _moment.moment, "Step", uses=Use.LIST | Use.FILTER),
        _field("in_time", _IN_TIME, "Done by its day", type=ColumnType.BOOLEAN),
    ),
    filters=(equals("person_id"), equals("step")),
    protections=tuple(
        protect(column, private=False)
        for column in (_task.status, _task.completed_at, _moment.due_on)
    ),
)

IN_TIME = Measure(
    "sales.follow_ups_in_time",
    "Follow-ups done in time",
    "Of the follow-ups due in the period, the share finished on or before the day "
    "first planned (the company's days). One not yet due is not counted.",
    _CODE,
    "share",
    "share",
    True,
    value="in_time",
    team="",
    where={"step": moments.FOLLOW_UP_DUE},
)


def _plan_follow_up(
    ctx: ListContext, about: About, values: Mapping[str, str], key: str
) -> str:
    """One open follow-up per lead: a second run plans nothing."""
    if about.kind != "lead":
        raise ActionRefused("This rule may not plan a follow-up")
    days = str(values.get("days") or "1").strip()
    if not days.isdigit() or int(days) > 365:
        raise ActionRefused("Give the days as a number up to 365")
    held = definitions._follow_up_state(ctx.db, ctx.tenant_id, [about.record_id]).get(
        about.record_id
    )
    if held is not None and held[1]:
        return "A follow-up is open already."
    on = company_day(ctx.db, ctx.tenant_id, ctx.now) + timedelta(days=int(days))
    definitions._follow_up(ctx, about.record_id, {"what": values.get("what"), "on": on})
    return "Follow-up planned."


offer_effect(
    Effect(
        code="plan_follow_up",
        label="Plan a follow-up of the lead",
        right="sales.lead.change",
        fields=(
            EffectField("what", "What to do"),
            EffectField("days", "In how many days"),
        ),
        run=_plan_follow_up,
    )
)


module_with_follow_ups: Any = replace(
    module,
    dependencies=(*module.dependencies, "projects"),
    works_with=tuple(code for code in module.works_with if code != "projects"),
    datasets=(*module.datasets, FOLLOW_UPS_DUE),
    contributions=(*module.contributions, Contribution(MEASURES_POINT, IN_TIME)),
)
