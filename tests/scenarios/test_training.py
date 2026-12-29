"""A training class: made, a person put on it, its session held and marked, the
class closed.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta

import pytest
from dotmac_kernel.lists import SaidRefusal
from dotmac_kernel.testing.kind_conformance import World
from dotmac_learning.models import Certificate
from dotmac_workforce.models import SkillOffer, WorkerSkill
from sqlalchemy import select

from tests.scenarios.journey import Held, act, make
from tests.scenarios.people import Cast

_HR = ("hr manager", "hr_manager")
_PLANNER = ("planner", "planner")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E53")
def test_a_class_is_held(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    learner = str(cast.person("second learner"))
    with cast.acting(*_HR) as ctx:
        make(
            ctx,
            held,
            f"{key}:class",
            "class",
            "learning_class",
            given={"name": f"Safety {held.run[:6]}", "discipline": "safety"},
        )
    with cast.acting(*_HR) as ctx:
        who = {"person": learner}
        act(
            ctx,
            held,
            f"{key}:add",
            "class",
            "learning_class",
            "add_member",
            values=who,
        )
    with cast.acting(*_HR) as ctx:
        make(
            ctx,
            held,
            f"{key}:session",
            "session",
            "learning_session",
            given={
                "cohort_id": held.ids["class"],
                "title": "Ladders",
                "starts_at": (ctx.now - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M"),
                "ends_at": ctx.now.strftime("%Y-%m-%dT%H:%M"),
            },
        )
    with cast.acting(*_HR) as ctx:
        came = {"person": learner, "came": "true"}
        act(
            ctx,
            held,
            f"{key}:mark",
            "session",
            "learning_session",
            "mark",
            values=came,
        )
    with cast.acting(*_HR) as ctx:
        act(ctx, held, f"{key}:close", "class", "learning_class", "close")
    with (
        pytest.raises(SaidRefusal) as said,
        cast.acting(*_HR) as ctx,
    ):
        late = {"person": learner}
        act(
            ctx,
            held,
            f"{key}:late",
            "class",
            "learning_class",
            "add_member",
            values=late,
        )
    assert said.value.word.default == "The class is closed."


@pytest.mark.journey("E53")
def test_attendance_gives_a_certificate_and_proposes_the_skill(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    learner = cast.person("second learner")

    def who_for(code: str) -> tuple[str, str]:
        return _PLANNER if code.startswith("workforce_") else _HR

    def press(name: str, code: str, action: str, step: str, **values: str) -> None:
        with cast.acting(*who_for(code)) as ctx:
            act(ctx, held, f"{key}:{step}", name, code, action, values=values or None)

    def new(name: str, code: str, /, **given: str) -> None:
        with cast.acting(*who_for(code)) as ctx:
            make(ctx, held, f"{key}:{name}", name, code, given=given)

    new("skill", "workforce_skill", code=f"S{held.run[:6]}", name="Ladder work")
    new(
        "course",
        "learning_course",
        slug=f"ladders-{held.run[:8]}",
        title="Ladders",
        discipline="safety",
        listed="false",
        certificate_validity_days="365",
        attendance_completes="true",
    )
    press("course", "learning_course", "skill", "skill-of", skill=held.ids["skill"])
    press("course", "learning_course", "publish", "publish")
    new(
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
        offer = ctx.db.scalars(
            select(SkillOffer).where(SkillOffer.worker_reference == str(learner))
        ).one()
        held.ids["offer"] = str(offer.id)
    press("offer", "workforce_skill_offer", "confirm", "level", proficiency="3")
    with cast.acting(*_PLANNER) as ctx:
        skill = ctx.db.scalars(
            select(WorkerSkill).where(WorkerSkill.worker_reference == str(learner))
        ).one()
        assert (str(skill.skill_id), skill.proficiency) == (held.ids["skill"], 3)
