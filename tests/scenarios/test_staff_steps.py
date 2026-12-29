"""An HR officer and an HR manager work the steps of joining and leaving lists
on their own list: Checked, Send back, Put back. Only those lists, only with the
list's right, never one's own, and a paper only with who may open it.
Written new, not run."""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID, uuid4

import pytest
from dotmac_kernel.list_action import ActionNotFound, run_action
from dotmac_kernel.lists import ActionRefused, RecordChanged
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from dotmac_people.models import Employee
from dotmac_projects import checklists, staff_steps
from dotmac_projects.contracts import TemplateDefinition, TemplateTask
from dotmac_projects.models import Project, ProjectTask, ProjectTemplateTask
from dotmac_projects.service import create_template
from dotmac_projects.staff_steps import SPEC
from sqlalchemy import select

from tests.scenarios.journey import Held, carry_out, make
from tests.scenarios.people import Cast, reached_at
from tests.scenarios.roles import HR

KEEPS = frozenset(
    {"projects.project.read", "projects.task.read", "projects.task.change"}
)
FINISHES = KEEPS | {"projects.project.change"}
OFFICER = ("the officer", "hr_officer")
MANAGER = ("the manager", "hr_manager")
STEPS = {
    "read": "Read the rules",
    "badge": "Badge given",
    "photo": "Photograph",  # a paper that may be missing
    "card": "Identity card",  # a paper that may not
}


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


class Staff:
    """Somebody taken on, with their joining list and, on asking, leaving list."""

    def __init__(self, cast: Cast, person: UUID) -> None:
        self.cast, self.person = cast, person
        self.held = Held()
        key = f"walk:{self.held.run}"
        codes = {what: f"{what}-{self.held.run[:8]}" for what in ("in", "out")}
        with cast.staff("hr", HR) as ctx:
            for what, spec in (
                ("in", checklists.JOINING_LIST),
                ("out", checklists.LEAVING_LIST),
            ):
                made = create_template(
                    ctx.db,
                    tenant_id=ctx.tenant_id,
                    definition=TemplateDefinition(
                        codes[what],
                        what,
                        tuple(
                            TemplateTask(key=k, title=title)
                            for k, title in STEPS.items()
                        ),
                    ),
                )
                for step in ctx.db.scalars(
                    select(ProjectTemplateTask).where(
                        ProjectTemplateTask.template_id == made.id,
                        ProjectTemplateTask.key.in_(("photo", "card")),
                    )
                ):
                    step.document = STEPS[step.key]
                    step.document_optional = step.key == "photo"
                upsert_by_key(
                    ctx.db,
                    checklists.DOMAIN,
                    spec.key,
                    codes[what],
                    tenant_id=ctx.tenant_id,
                )
        with cast.staff("hr", HR) as ctx:
            given = {
                "contact": reached_at(ctx, person),
                "use_them": "on",
                "joined_on": ctx.now.date().isoformat(),
            }
            make(ctx, self.held, f"{key}:e", "employee", "employee", given=given)

    def leaves(self) -> None:
        """The list the ending of an employment makes."""
        with self.cast.staff("hr", HR) as ctx:
            checklists.start(
                ctx.db,
                ctx.tenant_id,
                ctx.actor.id,
                UUID(self.held.ids["employee"]),
                "leaving",
                ctx.now.date(),
            )

    def step(self, what: str, title: str) -> UUID:
        with self.cast.staff("keeper", KEEPS) as ctx:
            return ctx.db.scalars(
                select(ProjectTask.id)
                .join(Project, Project.id == ProjectTask.project_id)
                .join(Employee, Employee.party_id == Project.about_id)
                .where(
                    Employee.id == UUID(self.held.ids["employee"]),
                    Project.code.startswith(f"{what}-"),
                    ProjectTask.title == title,
                )
            ).one()

    def to_check(self, task: UUID) -> None:
        """Whoever works the task sends it to be checked."""
        for action in ("start", "review"):
            with self.cast.staff("keeper", KEEPS) as ctx:
                carry_out(ctx, ProjectTask, action, task, key=uuid4().hex)


def press(
    cast: Cast, who: tuple[str, str], action: str, task: UUID, **values: str
) -> None:
    with cast.acting(*who) as ctx:
        assert SPEC.version is not None
        seen = SPEC.version.read(ctx, str(task))
        run_action(ctx, SPEC, action, str(task), values, seen, key=uuid4().hex)


def refused(
    cast: Cast,
    who: tuple[str, str],
    action: str,
    task: UUID,
    word: str = "",
    **values: str,
) -> None:
    """``word``: the sentence the person reads; empty: the row is not theirs or
    the press is not offered."""
    with pytest.raises((ActionRefused, ActionNotFound)) as said:
        press(cast, who, action, task, **values)
    if word:
        assert isinstance(said.value, ActionRefused)
        assert said.value.reason == f"people_lists.steps.{word}"


def shown(cast: Cast, who: tuple[str, str], *tasks: UUID) -> set[str]:
    with cast.acting(*who) as ctx:
        return set(SPEC.reader.records(ctx, [str(one) for one in tasks]))


def state(cast: Cast, task: UUID) -> tuple[str, str]:
    with cast.staff("keeper", KEEPS) as ctx:
        row = ctx.db.get(ProjectTask, task)
        return str(row.status), row.sent_back_because or ""


@pytest.mark.journey("E46")
def test_an_hr_officer_works_joining_steps_and_no_others(cast: Cast) -> None:
    new = Staff(cast, cast.person("a starter"))
    new.leaves()
    rules, joining_badge = (new.step("joining", STEPS[k]) for k in ("read", "badge"))
    leaving = new.step("leaving", STEPS["read"])
    assert shown(cast, OFFICER, rules, leaving) == {str(rules)}

    refused(cast, OFFICER, "checked", rules)  # still open: not offered
    new.to_check(rules)
    press(cast, OFFICER, "send_back", rules, why="Sign the last page.")
    assert state(cast, rules) == ("todo", "Sign the last page.")
    new.to_check(rules)
    press(cast, OFFICER, "checked", rules)
    assert state(cast, rules)[0] == "done"
    press(cast, OFFICER, "put_back", rules)
    assert state(cast, rules)[0] == "todo"

    new.to_check(leaving)
    refused(cast, OFFICER, "checked", leaving)
    assert state(cast, leaving)[0] == "review"

    # a finished list is fixed
    new.to_check(joining_badge)
    press(cast, OFFICER, "checked", joining_badge)
    with cast.staff("keeper", KEEPS) as ctx:
        task = ctx.db.get(ProjectTask, joining_badge)
        assert task is not None and task.project_id is not None
        project = task.project_id
    with cast.staff("keeper", FINISHES) as ctx:
        carry_out(ctx, Project, "complete", project, key=uuid4().hex)
    refused(cast, OFFICER, "put_back", joining_badge, "finished")


def test_an_hr_manager_checks_papers_and_leaving_steps(cast: Cast) -> None:
    new = Staff(cast, cast.person("another starter"))
    new.leaves()
    photo, card = (new.step("joining", STEPS[k]) for k in ("photo", "card"))
    leaving = new.step("leaving", STEPS["read"])
    for task in (photo, card, leaving):
        new.to_check(task)

    refused(cast, OFFICER, "checked", photo, "paper")  # may not open one
    refused(cast, OFFICER, "send_back", photo, "paper", why="Too dark.")
    press(cast, MANAGER, "checked", photo)
    refused(cast, MANAGER, "checked", card, "no_paper")
    press(cast, MANAGER, "checked", leaving)
    assert [state(cast, one)[0] for one in (photo, card, leaving)] == [
        "done",
        "review",
        "done",
    ]


def test_nobody_checks_their_own_list_or_another_projects_task(cast: Cast) -> None:
    mine = Staff(cast, cast.hired(*MANAGER))
    own = mine.step("joining", STEPS["read"])
    mine.to_check(own)
    refused(cast, MANAGER, "checked", own, "own")
    assert state(cast, own)[0] == "review"

    with cast.staff("keeper", KEEPS) as ctx:
        project = Project(
            tenant_id=ctx.tenant_id,
            code=f"site-{mine.held.run[:8]}",
            name="A site",
            status="planned",
            priority="normal",
            created_by_id=ctx.actor.id,
            about_id=mine.person,
        )
        ctx.db.add(project)
        ctx.db.flush()
        task = ProjectTask(
            tenant_id=ctx.tenant_id,
            project_id=project.id,
            title="Dig",
            priority="normal",
            created_by_id=ctx.actor.id,
        )
        ctx.db.add(task)
        ctx.db.flush()
        other = task.id
    mine.to_check(other)
    assert shown(cast, OFFICER, other) == set()
    refused(cast, OFFICER, "checked", other)
    assert state(cast, other)[0] == "review"


def test_each_step_is_sent_back_with_its_own_reason() -> None:
    """Ticked rows are checked or put back together, never sent back."""
    assert [a.code for a in SPEC.bulk_actions()] == ["checked", "put_back"]


def test_a_step_sent_back_meanwhile_is_not_marked_done(cast: Cast) -> None:
    """Two of HR at once: the second has the step on the screen still."""
    new = Staff(cast, cast.person("a third starter"))
    rules = new.step("joining", STEPS["read"])
    new.to_check(rules)
    with (
        pytest.raises((ActionRefused, RecordChanged)) as said,
        cast.acting(*MANAGER) as ctx,
    ):
        assert SPEC.version is not None
        read = ctx.db.get(ProjectTask, rules)  # held by this session
        seen = SPEC.version.read(ctx, str(rules))
        press(cast, OFFICER, "send_back", rules, why="Sign the last page.")
        assert read is not None and read.status == "review"
        run_action(ctx, SPEC, "checked", str(rules), {}, seen, key=uuid4().hex)
    if isinstance(said.value, ActionRefused):
        assert said.value.reason == "people_lists.steps.moved"
    assert state(cast, rules) == ("todo", "Sign the last page.")


def test_what_the_company_asks_at_done_is_asked_here_too(
    cast: Cast, monkeypatch: pytest.MonkeyPatch
) -> None:
    new = Staff(cast, cast.person("a fourth starter"))
    rules = new.step("joining", STEPS["read"])
    new.to_check(rules)
    monkeypatch.setattr(staff_steps, "missing", lambda *_: ("a company need",))
    refused(cast, OFFICER, "checked", rules, "needs")
    assert state(cast, rules)[0] == "review"
