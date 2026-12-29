"""A course with a lesson is required of a job title; the person holding it sees
it as to do, attends the class, is confirmed, and sees it as done. Written new,
not run.

The HR manager makes the course and the class; the administrator writes the
lesson, as the standard pack gives that to nobody else.

Known stop: D-1383, no page makes a programme or an event, and nobody can set,
take or grade a test there.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from uuid import UUID

import pytest
from dotmac_kernel.testing.commands import refused_saying
from dotmac_kernel.testing.kind_conformance import World
from dotmac_learning.curriculum_models import Chapter
from dotmac_learning.models import Certificate
from dotmac_people import web, work
from sqlalchemy import select

from tests.scenarios.hired_staff import employed, own_address
from tests.scenarios.journey import Held, act, make
from tests.scenarios.people import Cast

__all__ = ["own_address"]

_BOSS = ("first administrator", "staff")
_HR = ("hr manager", "hr_manager")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E53")
def test_a_required_course_is_done(cast: Cast, own_address: None) -> None:
    held = Held()
    key = f"walk:{held.run}"
    slug = f"ladders-{held.run[:8]}"

    def new(who: tuple[str, str], name: str, code: str, /, **given: str) -> None:
        with cast.acting(*who) as ctx:
            make(ctx, held, f"{key}:{name}", name, code, given=given)

    def press(name: str, code: str, action: str, step: str, **values: str) -> None:
        with cast.acting(*_HR) as ctx:
            act(ctx, held, f"{key}:{step}", name, code, action, values=values or None)

    def shown() -> list[str]:
        with cast.acting("learner", "staff") as ctx:
            own = work.staff_of(ctx.db, ctx.tenant_id, learner)
            return [state for _, _, state in web._required(ctx.db, ctx.tenant_id, own)]

    new(_HR, "title", "job_title", code=held.run[:8], name=f"Fitter {held.run[:8]}")
    learner = employed(
        cast, held, key, "employee", who="learner", as_title=held.ids["title"]
    )
    with cast.acting(*_HR) as ctx:
        due = (ctx.now.date() + timedelta(days=30)).isoformat()
    new(
        _HR,
        "course",
        "learning_course",
        slug=slug,
        title="Ladders",
        discipline="safety",
        listed="false",
        certificate_validity_days="365",
        attendance_completes="true",
    )
    lesson = {
        "course_id": held.ids["course"],
        "number": "1",
        "title": "Three points of contact",
        "body_md": "Two hands and one foot, or two feet and one hand.",
    }
    new(_BOSS, "lesson", "learning_lesson", **lesson)
    with (
        refused_saying("The course has a lesson of that number already."),
        cast.acting(*_BOSS) as ctx,
    ):
        make(ctx, held, f"{key}:twice", "twice", "learning_lesson", given=lesson)
    press("course", "learning_course", "publish", "publish")
    new(
        _HR,
        "required",
        "required_course",
        designation_id=held.ids["title"],
        course_code=slug,
        required_by=due,
    )
    assert shown() == ["To do"]

    new(
        _HR,
        "class",
        "learning_class",
        name=f"Ladders {held.run[:6]}",
        discipline="safety",
        course_id=held.ids["course"],
    )
    press("class", "learning_class", "add_member", "add", person=str(learner))
    with cast.acting(*_HR) as ctx:
        starts = (ctx.now - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M")
        ends = ctx.now.strftime("%Y-%m-%dT%H:%M")
    new(
        _HR,
        "session",
        "learning_session",
        cohort_id=held.ids["class"],
        title="Practice",
        starts_at=starts,
        ends_at=ends,
    )
    press(
        "session",
        "learning_session",
        "mark",
        "mark",
        person=str(learner),
        came="true",
    )
    press(
        "class",
        "learning_class",
        "confirm_attendance",
        "confirm",
        person=str(learner),
    )
    with cast.acting(*_HR) as ctx:
        certificate = ctx.db.scalars(
            select(Certificate).where(
                Certificate.tenant_id == ctx.tenant_id,
                Certificate.person_id == learner,
            )
        ).one()
        assert str(certificate.course_id) == held.ids["course"]
        written = ctx.db.scalars(
            select(Chapter.title).where(
                Chapter.tenant_id == ctx.tenant_id,
                Chapter.course_id == UUID(held.ids["course"]),
            )
        ).all()
        assert written == ["Three points of contact"]
    assert shown() == ["Done"]
