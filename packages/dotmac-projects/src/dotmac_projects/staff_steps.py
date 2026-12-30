"""The steps of joining and leaving lists, for who takes people on and ends
their employment. A list of its own: it gives nothing over another project's
task, no edit, no reassigning and no cancelling. A link: it reads projects'
tasks and runs exactly while the joining and leaving lists do."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from types import SimpleNamespace
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import Contribution, Partner, active_contributions
from dotmac_kernel.dataset_query import for_company
from dotmac_kernel.display import company_day
from dotmac_kernel.lists import (
    ActionField,
    ActionKind,
    ActionRefused,
    ActionSpec,
    FilterSpec,
    ListContext,
    ListSpec,
    VersionSpec,
    list_slot,
)
from dotmac_kernel.models import Party
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.needs import missing
from dotmac_kernel.records import RelationSpec
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_kernel.web_surfaces import WebPage, WebSurfaceContribution
from dotmac_kernel.wording import ColumnCatalogueSpec, ColumnSpec
from dotmac_people import staff_seen
from fastapi import APIRouter
from sqlalchemy import or_, select

from dotmac_projects import finishing
from dotmac_projects.contracts import (
    LEAVING_DAY_POINT,
    TASK_DOCUMENTS_POINT,
    TaskDocuments,
    TaskStatus,
)
from dotmac_projects.models import (
    Project,
    ProjectMember,
    ProjectTask,
    ProjectTaskAssignee,
)
from dotmac_projects.records import _still_member
from dotmac_projects.service import work_list_step

LIST: Final = "people_lists.steps"
ROUTE: Final = "people_list_steps"
#: Joining steps ask what taking on asks; leaving steps what ending asks.
JOIN_RIGHT: Final = "people.employee.change"
LEAVE_RIGHT: Final = "people.employee.end"
#: Who may open a paper, and so may approve or return it.
PAPERS: Final = "people.private.read"
_LISTS: Final = (
    ("joining-", "Joining", JOIN_RIGHT),
    ("leaving-", "Leaving", LEAVE_RIGHT),
)
_STATUS: Final = {
    "backlog": "Not started",
    "todo": "To do",
    "in_progress": "Under way",
    "blocked": "Blocked",
    "review": "To check",
    "done": "Done",
    "canceled": "Cancelled",
}

#: Reads the day on any leaving list.
_DAY_RIGHT: Final = "people.last_day.read"


class _LeavingDays:
    """The last working day a leaving list is about, for its lead, its members,
    who holds an open task in it, and who may read last working days."""

    def days(
        self, db: Any, tenant_id: UUID, viewer: Any, project_ids: Sequence[UUID]
    ) -> dict[UUID, date]:
        seen = staff_seen(tenant_id).subquery()
        query = (
            select(Project.id, seen.c.last_day)
            .join(
                seen,
                (seen.c.tenant_id == Project.tenant_id)
                & (seen.c.person_id == Project.about_id),
            )
            .where(
                Project.tenant_id == tenant_id,
                Project.id.in_(project_ids),
                Project.code.startswith("leaving-"),
                Project.status != "canceled",
                seen.c.last_day.is_not(None),
            )
        )
        if not viewer.holds(_DAY_RIGHT):
            me = viewer.person_id
            member = select(ProjectMember.project_id).where(
                ProjectMember.person_id == me, _still_member()
            )
            holds = select(ProjectTask.project_id).where(
                ProjectTask.is_active.is_(True),
                ProjectTask.status.not_in(
                    (TaskStatus.DONE.value, TaskStatus.CANCELED.value)
                ),
                or_(
                    ProjectTask.assignee_id == me,
                    ProjectTask.id.in_(
                        select(ProjectTaskAssignee.task_id).where(
                            ProjectTaskAssignee.assignee_id == me
                        )
                    ),
                ),
            )
            query = query.where(
                or_(
                    Project.owner_id == me,
                    Project.id.in_(member),
                    Project.id.in_(holds),
                )
            )
        return dict(db.execute(for_company(query, db, tenant_id)).tuples().all())


router = APIRouter(prefix="/joining-steps", tags=["web"])
list_slot(router, LIST, name=ROUTE, path="/steps", permission=JOIN_RIGHT)


@dataclass(frozen=True, slots=True)
class _Step:
    task: ProjectTask
    project: Project
    person: str
    list_name: str


def _steps(ctx: ListContext, only: str = "", one: UUID | None = None) -> list[_Step]:
    """The steps this person is shown, and no other: a task of a joining or
    leaving list about somebody on the staff, of a list whose right they hold.
    Every press asks here again."""
    mine = [(code, word) for code, word, right in _LISTS if ctx.can(right)]
    if not mine or not ctx.can(JOIN_RIGHT):
        return []
    seen = staff_seen(ctx.tenant_id).subquery()
    query = (
        select(ProjectTask, Project, seen.c.name)
        .join(
            Project,
            (Project.tenant_id == ProjectTask.tenant_id)
            & (Project.id == ProjectTask.project_id),
        )
        .join(
            seen,
            (seen.c.tenant_id == Project.tenant_id)
            & (seen.c.person_id == Project.about_id),
        )
        .where(
            ProjectTask.tenant_id == ctx.tenant_id,
            ProjectTask.is_active.is_(True),
            Project.is_active.is_(True),
            or_(*(Project.code.startswith(code) for code, _ in mine)),
        )
        .order_by(seen.c.name, Project.code, ProjectTask.title)
    )
    if only:
        try:
            query = query.where(seen.c.id == UUID(only))
        except ValueError:
            return []
    if one is not None:
        query = query.where(ProjectTask.id == one)
    found: dict[UUID, _Step] = {}
    for task, project, person in ctx.db.execute(query):
        name = next(word for code, word in mine if project.code.startswith(code))
        found.setdefault(task.id, _Step(task, project, person, name))
    return list(found.values())


def _with_papers(ctx: ListContext, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Whether each has its paper, never its name. Asked file by file, so only
    for the rows about to be shown."""
    for row in rows:
        if not row["asked"]:
            row["paper"] = "none asked"
            continue
        held = any(
            one.held(ctx.db, ctx.tenant_id, UUID(row["id"]))
            for one in active_contributions(TASK_DOCUMENTS_POINT)
            if isinstance(one, TaskDocuments)
        )
        row["paper"] = "there" if held else "not there"
    return rows


def _rows(ctx: ListContext, steps: Sequence[_Step]) -> list[dict[str, Any]]:
    holders = dict(
        ctx.db.execute(
            select(Party.id, Party.display_name).where(
                Party.tenant_id == ctx.tenant_id,
                Party.id.in_({s.task.assignee_id for s in steps if s.task.assignee_id}),
            )
        ).all()
    )
    done_by = finishing.marked_done_by(
        ctx.db,
        SimpleNamespace(tenant_id=ctx.tenant_id),
        [s.task.id for s in steps],
        None,
    )
    return [
        {
            "id": str(s.task.id),
            "person": s.person,
            "list": s.list_name,
            "step": s.task.title,
            "holder": holders.get(s.task.assignee_id, "Nobody"),
            "due": company_day(ctx.db, ctx.tenant_id, s.task.due_at)
            if s.task.due_at
            else None,
            "status": _STATUS.get(str(s.task.status), str(s.task.status)),
            "sent_back": s.task.sent_back_because or "",
            "done_by": done_by.get(s.task.id, ""),
            "asked": bool(s.task.document),
            "changed": f"{s.task.status}:{s.task.assignee_id}:{s.task.updated_at}",
        }
        for s in steps
    ]


_SEARCHED: Final = ("person", "list", "step", "holder", "status")


class _Reader:
    @property
    def permissions(self) -> frozenset[str]:
        return frozenset({JOIN_RIGHT, LEAVE_RIGHT, PAPERS})

    def _all(self, ctx: ListContext, query: Any) -> list[dict[str, Any]]:
        steps = _steps(ctx, query.filter_value("employee") or "")
        if query.filter_value("check"):
            steps = [s for s in steps if s.task.status == "review"]
        needle = (query.search or "").strip().casefold()
        return [
            row
            for row in _rows(ctx, steps)
            if not needle or any(needle in row[k].casefold() for k in _SEARCHED)
        ]

    def page(self, ctx: ListContext, query: Any) -> list[dict[str, Any]]:
        def value(row: Mapping[str, Any], key: str) -> str:
            return str(row.get(key) or "").casefold()

        page, _meta = query.page_of(self._all(ctx, query), value)
        return _with_papers(ctx, page)

    def count(self, ctx: ListContext, query: Any) -> int:
        return len(self._all(ctx, query))

    def records(
        self, ctx: ListContext, ids: Sequence[str]
    ) -> dict[str, dict[str, Any]]:
        wanted = set(ids)
        steps = [s for s in _steps(ctx) if str(s.task.id) in wanted]
        return {row["id"]: row for row in _with_papers(ctx, _rows(ctx, steps))}

    def ids(self, ctx: ListContext, query: Any, *, limit: int) -> list[str]:
        return [row["id"] for row in self._all(ctx, query)][:limit]

    def rows(self, ctx: ListContext, query: Any, *, limit: int) -> list[dict[str, Any]]:
        return _with_papers(ctx, self._all(ctx, query)[:limit])


def _version(ctx: ListContext, record_id: str) -> str | None:
    found = _Reader().records(ctx, [record_id]).get(record_id)
    return None if found is None else str(found["changed"])


def _word(code: str, said: str) -> T:
    return T(f"people_lists.steps.{code}", said)


_NOT_LISTED: Final = _word("not_listed", "This step is not on your list")
_OWN: Final = _word("own", "Somebody else does this for you.")
_SERVICE: Final = _word("service", "Somebody else marks this done.")
_PAPER_RIGHT: Final = _word("paper", "Whoever may read private details checks a paper.")
_NO_PAPER: Final = _word("no_paper", "Its paper is not there yet.")
_REASON: Final = _word("reason", "Say why it goes back.")
_NEEDS: Final = _word(
    "needs", "Something the company asks for this step is still missing."
)
#: What the step itself refuses, in projects' own words.
_STEP_WORDS: Final = {
    said: _word(code, said)
    for code, said in (
        ("moved", finishing.NOT_WAITING),
        ("waits", finishing.WAITS),
        ("open_part", finishing.OPEN_PART),
        ("finished", finishing.PROJECT_FINISHED),
    )
}


def _refused(ctx: ListContext, code: str, task: ProjectTask) -> str | None:
    """Asked again with the step held: rights and list, own list, service, paper."""
    found = _steps(ctx, one=task.id)
    if not found:
        return _NOT_LISTED.message_id
    if str(found[0].project.about_id) == str(ctx.actor_id):
        return _OWN.message_id
    if task.starts_service:
        return _SERVICE.message_id
    if code != "reopen" and task.document and not ctx.can(PAPERS):
        return _PAPER_RIGHT.message_id
    # what the company itself asks at Done, which the task's own page asks
    if code == "done" and missing(ctx, ProjectTask, task, "done"):
        return _NEEDS.message_id
    return None


def _press(code: str) -> Any:
    def run(
        ctx: ListContext, record_id: str, values: Mapping[str, Any], expected: Any
    ) -> None:
        try:
            task_id = UUID(record_id)
        except ValueError:
            raise ActionRefused(_NOT_LISTED) from None
        if not _steps(ctx, one=task_id):
            raise ActionRefused(_NOT_LISTED)
        why = str(values.get("why") or "").strip()
        if code == "send_back" and not why:
            raise ActionRefused(_REASON)
        said = work_list_step(
            ctx.db,
            tenant_id=ctx.tenant_id,
            task_id=task_id,
            code=code,
            reason=why,
            now=ctx.now,
            actor_id=str(ctx.actor_id),
            check=lambda task: _refused(ctx, code, task),
        )
        if said is None:
            return
        words = (_NOT_LISTED, _OWN, _SERVICE, _PAPER_RIGHT, _NEEDS)
        raise ActionRefused(
            next((w for w in words if w.message_id == said), None)
            or _STEP_WORDS.get(said, _NO_PAPER)
        )

    return run


def _action(
    code: str, name: str, label: str, effect: str, *, bulk: bool = True, **more: Any
) -> ActionSpec:
    return ActionSpec(
        name,
        T(f"people_lists.action.{name}", label),
        JOIN_RIGHT,
        _press(code),
        confirm=T(f"people_lists.action.{name}.effect", effect),
        bulk=bulk,
        refusals=(
            _NOT_LISTED,
            _OWN,
            _SERVICE,
            _PAPER_RIGHT,
            _NO_PAPER,
            _NEEDS,
            _REASON,
            *_STEP_WORDS.values(),
        ),
        how=ActionKind.CHANGE,
        **more,
    )


def _to_check(row: Mapping[str, Any]) -> bool:
    return bool(row["status"] == _STATUS["review"])


def _done(row: Mapping[str, Any]) -> bool:
    return bool(row["status"] == _STATUS["done"])


def _column(key: str, label: str, **more: Any) -> ColumnSpec:
    return ColumnSpec(key, T(f"people_lists.col.{key}", label), True, **more)


CATALOGUE: Final = ColumnCatalogueSpec(
    LIST,
    (
        _column("person", "Staff member", sortable=True),
        _column("list", "List", sortable=True),
        _column("step", "Step", sortable=True),
        _column("holder", "Who has it", sortable=True),
        _column("due", "Due", kind="date", sortable=True),
        _column("status", "Status", sortable=True),
        _column("sent_back", "Sent back because"),
        _column("done_by", "Marked done by"),
        _column("paper", "Paper"),
    ),
    default_sort="person",
    default_direction="asc",
    page_size=50,
    page_sizes=(25, 50, 100),
)

SPEC: Final = ListSpec(
    code=LIST,
    title=T("people_lists.list.steps", "Joining and leaving steps"),
    route=ROUTE,
    read=JOIN_RIGHT,
    columns=LIST,
    reader=_Reader(),
    version=VersionSpec(of=lambda row: str(row["changed"]), read=_version),
    filters=(
        FilterSpec(
            "employee",
            T("people_lists.filter.employee", "Staff member"),
            record="employee",
        ),
        FilterSpec(
            "check",
            T("people_lists.filter.check", "To check"),
            options=(("yes", T("people_lists.filter.check.yes", "To check")),),
        ),
    ),
    actions=(
        _action(
            "done",
            "checked",
            "Checked",
            "It is marked done.",
            applies_to=_to_check,
        ),
        _action(
            "send_back",
            "send_back",
            "Send back",
            "It goes back to who has it, with your reason.",
            # one at a time: each person gets their own reason
            bulk=False,
            applies_to=_to_check,
            fields=(
                ActionField(
                    "why",
                    T("people_lists.field.why", "Why it goes back"),
                    "textarea",
                    required=True,
                    max_length=400,
                ),
            ),
        ),
        _action(
            "reopen",
            "put_back",
            "Put back",
            "It is to be done again.",
            applies_to=_done,
        ),
    ),
)

RELATION: Final = RelationSpec(
    key="joining_steps",
    label=T("people_lists.relation.steps", "Joining and leaving steps"),
    of="employee",
    list_code=LIST,
    filter="employee",
    columns=("step", "status"),
)

module = ModuleManifest(
    code="people_lists_steps",
    version="0.1.0",
    joins=("people", "people_lists", "projects"),
    job_package="dotmac_projects",
    effects=("none",),
    contributions=(
        Contribution(LEAVING_DAY_POINT, Partner("people_lists", _LeavingDays())),
    ),
    lists=(SPEC,),
    column_catalogues=(CATALOGUE,),
    relations=(RELATION,),
    web_surfaces=(
        WebSurfaceContribution(
            code="people_lists_pages",
            facet="staff_admin",
            routers=(router,),
            pages=(WebPage(ROUTE, SPEC.title),),
            supported_ui_contract_versions=frozenset({1}),
        ),
    ),
)

__all__ = ["CATALOGUE", "RELATION", "ROUTE", "SPEC", "module", "router"]
