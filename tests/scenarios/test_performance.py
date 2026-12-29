"""Performance over one round: result areas and templates, goals with measured
values, the appraisal from self-assessment to the final talk with a colleague's
feedback, the improvement plan a low result makes, the scorecard and the weekly
meeting report.

Everybody is hired with a role of the pack: HR (hr_manager), a leader
(team_lead), and two staff who act from their own pages. Written new, not run.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from dotmac_kernel.datasets import OWN
from dotmac_kernel.doctype_resource import change_own, create_own, own_version, save
from dotmac_kernel.lists import ListContext
from dotmac_kernel.testing.commands import refused_saying
from dotmac_kernel.testing.kind_conformance import World
from dotmac_performance.appraisals import (
    FEEDBACK_SECTION,
    Appraisal,
    AppraisalArea,
    AppraisalFeedback,
)
from dotmac_performance.goals import Goal, GoalMeasure
from dotmac_performance.lists import AppraisalTemplate, GoalTemplate
from dotmac_performance.meetings import MeetingReport, MeetingTodo
from dotmac_performance.plans import ImprovementPlan, Scorecard
from dotmac_performance.rounds import AppraisalRound
from dotmac_performance.settings import CALIBRATION, LOW_SCORE_PLAN
from sqlalchemy import select

from tests.scenarios.company import reporting_line
from tests.scenarios.journey import Held, Missing, carry_out, gap, kind, make
from tests.scenarios.people import Cast, reached_at, sees


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _version(ctx: ListContext, code: str, record_id: str) -> str | None:
    spec = kind(code).kind.declared.spec
    held = spec.version
    return None if held is None or held.read is None else held.read(ctx, record_id)


def _new(
    ctx: ListContext,
    code: str,
    values: dict[str, str],
    lines: dict[str, list[dict[str, str]]] | None = None,
) -> str:
    """A new record by its page's form: only what a person types."""
    key = f"walk:{uuid.uuid4().hex}"
    return save(ctx, kind(code), None, values, lines or {}, None, key=key)


def _write(
    ctx: ListContext,
    code: str,
    record_id: str,
    values: dict[str, str],
    lines: dict[str, list[dict[str, str]]] | None = None,
) -> None:
    """The record's page saved, with its lines where given."""
    seen = _version(ctx, code, record_id)
    key = f"walk:{uuid.uuid4().hex}"
    save(ctx, kind(code), record_id, values, lines or {}, seen, key=key)


def _press(
    ctx: ListContext, model: type, action: str, record_id: str, **more: Any
) -> None:
    key = f"walk:{uuid.uuid4().hex}"
    carry_out(ctx, model, action, UUID(record_id), key=key, **more)


def _status(ctx: ListContext, model: Any, record_id: str) -> str:
    row = ctx.db.get(model, UUID(record_id), populate_existing=True)
    return str(row.status)


@pytest.mark.journey("E52", part=True)
def test_a_round_of_performance(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    run = held.run[:8]
    colleague = cast.hired("colleague", "staff")
    cast.hired("hr", "hr_manager")
    worker = reporting_line(
        cast, held, f"{key}:line", ("worker", "staff"), ("leader", "team_lead")
    )["worker"]
    who = held.ids["line:worker:employee"]
    lead = held.ids["line:leader:employee"]
    with cast.acting("hr", "hr_manager") as ctx:
        today = ctx.now.date()
        make(
            ctx,
            held,
            f"{key}:colleague",
            "colleague",
            "employee",
            given={
                "contact": reached_at(ctx, colleague),
                "use_them": "on",
                "joined_on": today.isoformat(),
            },
        )
    peer = held.ids["colleague"]
    later = today + timedelta(days=90)

    # the company's choices: results are compared, a low one drafts a plan
    cast.switch_on(CALIBRATION)
    cast.switch_on(LOW_SCORE_PLAN)

    # the lists, and the template that is put in use
    with cast.acting("hr", "hr_manager") as ctx:
        quality = _new(
            ctx, "result_area", {"code": f"Q{run}", "name": "Quality", "active": "true"}
        )
        service = _new(
            ctx, "result_area", {"code": f"S{run}", "name": "Service", "active": "true"}
        )
        template_goal = _new(
            ctx,
            "goal_template",
            {
                "name": f"Visits closed {run}",
                "result_area_id": service,
                "counted": "number",
                "often": "quarterly",
                "view": "work",
                "target": "20",
                "unit": "visits",
                "active": "true",
            },
        )
        template = _new(
            ctx,
            "appraisal_template",
            {"code": f"A{run}", "name": f"Field staff {run}"},
            {
                "template_area": [
                    {"result_area_id": quality, "weight": "60"},
                    {"result_area_id": service, "weight": "40"},
                ]
            },
        )
        _press(ctx, AppraisalTemplate, "use", template)

    # a goal given from the template, and one the person proposes themselves
    with cast.acting("hr", "hr_manager") as ctx:
        _press(
            ctx,
            GoalTemplate,
            "give",
            template_goal,
            values={
                "staff_member": who,
                "start_day": today.isoformat(),
                "end_day": later.isoformat(),
            },
        )
        given = ctx.db.scalars(select(Goal.id).where(Goal.employee_id == UUID(who)))
        goal = str(given.one())
    with cast.outside(OWN, worker) as ctx:
        proposed = str(
            create_own(
                ctx,
                kind("goal"),
                {
                    "name": f"Learn splicing {run}",
                    "from_day": today.isoformat(),
                    "until_day": later.isoformat(),
                    "target": "1",
                },
                uuid.uuid4().hex,
            )
        )
    with cast.acting("leader", "team_lead") as ctx:
        _press(ctx, Goal, "start", goal)
        _press(ctx, Goal, "start", proposed)
    with cast.acting("leader", "team_lead") as ctx:
        _press(
            ctx,
            Goal,
            "record_value",
            goal,
            values={
                "value_date": today.isoformat(),
                "value": "20",
                "proof": "Made-up visit sheet",
            },
        )
        measure = str(
            ctx.db.scalars(
                select(GoalMeasure.id).where(GoalMeasure.goal_id == UUID(goal))
            ).one()
        )
    with cast.acting("hr", "hr_manager") as ctx:
        _press(ctx, GoalMeasure, "approve", measure)
        assert _status(ctx, Goal, goal) == "achieved"
    with cast.acting("leader", "team_lead") as ctx:
        _press(ctx, Goal, "complete", goal)
        _press(
            ctx,
            Goal,
            "miss",
            proposed,
            reason="No course was held",
        )
        assert _status(ctx, Goal, proposed) == "missed"

    # the round, opened: one appraisal for each, the leader named as reviewer
    with cast.acting("hr", "hr_manager") as ctx:
        round_ = _new(
            ctx,
            "appraisal_round",
            {
                "code": f"R{run}",
                "name": f"Round {run}",
                "judged_from": (today - timedelta(days=90)).isoformat(),
                "judged_until": today.isoformat(),
                "runs_from": today.isoformat(),
                "runs_until": later.isoformat(),
                "self_due": (today + timedelta(days=2)).isoformat(),
                "with_probation": "true",
            },
        )
        _press(ctx, AppraisalRound, "open", round_)
        row = ctx.db.scalars(
            select(Appraisal).where(
                Appraisal.round_id == UUID(round_),
                Appraisal.employee_id == UUID(who),
            )
        ).one()
        appraisal = str(row.id)
        assert str(row.reviewer_id) == lead
        areas = [
            str(one)
            for one in ctx.db.scalars(
                select(AppraisalArea.id)
                .where(AppraisalArea.appraisal_id == row.id)
                .order_by(AppraisalArea.line)
            )
        ]
        assert len(areas) == 2
    # the daily job reminds of the self-assessment that is nearly due
    reminded = cast.run_job("performance", "performance.daily")
    assert reminded.counters["appraisals"] >= 1, "nobody is reminded"

    # a colleague is asked, and answers from their own page
    with cast.acting("leader", "team_lead") as ctx:
        _press(
            ctx,
            Appraisal,
            "ask_feedback",
            appraisal,
            values={"colleague": peer, "relation_to": "peer"},
        )
    with cast.outside(OWN, colleague) as ctx:
        answer = ctx.db.scalars(
            select(AppraisalFeedback).where(
                AppraisalFeedback.appraisal_id == UUID(appraisal)
            )
        ).one()
        feedback = str(answer.id)
        change_own(
            ctx,
            kind("appraisal_feedback"),
            answer.id,
            {
                "score": "3",
                "strong_points": "Patient with customers",
                "better": "Write the sheet the same day",
                "remarks": "",
            },
            own_version(answer),
        )
    with cast.outside(OWN, colleague) as ctx:
        _press(ctx, AppraisalFeedback, "send", feedback)

    # the person's own side, from "My appraisal"
    for number, area in enumerate(areas):
        with cast.outside(OWN, worker) as ctx:
            line = ctx.db.get(AppraisalArea, UUID(area))
            change_own(
                ctx,
                kind("appraisal_area"),
                line.id,
                {
                    "result": f"Made-up result {number}",
                    "self_mark": "3",
                    "self_words": "",
                },
                own_version(line),
            )
    with cast.outside(OWN, worker) as ctx:
        row = ctx.db.get(Appraisal, UUID(appraisal))
        change_own(
            ctx,
            kind("appraisal"),
            row.id,
            {
                "self_summary": "A made-up quarter",
                "achievements": "All visits closed",
                "difficulties": "",
                "wishes": "Splicing",
            },
            own_version(row),
        )
    with cast.outside(OWN, worker) as ctx:
        _press(ctx, Appraisal, "send_self", appraisal)

    # the leader reads the feedback and writes the review: low, so a plan is made
    with cast.acting("leader", "team_lead") as ctx:
        said = FEEDBACK_SECTION.loader(ctx, appraisal, limit=10, offset=0)
        assert any("Patient with customers" in str(entry) for entry in said)
        _write(
            ctx,
            "appraisal",
            appraisal,
            {"manager_summary": "Below what was agreed"},
            {
                "appraisal_area": [
                    {
                        "id": area,
                        "version": _version(ctx, "appraisal_area", area),
                        "manager_score": "2",
                        "manager_words": "Made-up words",
                        **({"goal_id": goal} if area == areas[1] else {}),
                    }
                    for area in areas
                ]
            },
        )
    with cast.acting("leader", "team_lead") as ctx:
        _press(ctx, Appraisal, "send_review", appraisal)
        plan = str(
            ctx.db.scalars(
                select(ImprovementPlan.id).where(
                    ImprovementPlan.appraisal_id == UUID(appraisal)
                )
            ).one()
        )

    # HR compares the round's results and sets the final score
    with cast.acting("hr", "hr_manager") as ctx:
        _press(ctx, AppraisalRound, "review", round_)
        _press(ctx, AppraisalRound, "calibrate", round_)
    with cast.acting("hr", "hr_manager") as ctx:
        _write(
            ctx,
            "appraisal",
            appraisal,
            {},
            {
                "appraisal_area": [
                    {
                        "id": areas[0],
                        "version": _version(ctx, "appraisal_area", areas[0]),
                        "final_score": "3",
                    }
                ]
            },
        )
    with cast.acting("leader", "team_lead") as ctx:
        _write(ctx, "appraisal", appraisal, {"talk_notes": "Made-up talk"})

    # the plan: what must improve, started, reviewed, given more time, improved
    with cast.acting("leader", "team_lead") as ctx:
        _write(
            ctx,
            "improvement_plan",
            plan,
            {},
            {
                "improvement_item": [
                    {
                        "what": "Sheets written the same day",
                        "measure": "No sheet older than a day",
                        "by_day": later.isoformat(),
                    }
                ]
            },
        )
        _press(ctx, ImprovementPlan, "activate", plan)
    with cast.acting("leader", "team_lead") as ctx:
        _write(
            ctx,
            "improvement_plan",
            plan,
            {},
            {
                "improvement_review": [
                    {"held_on": today.isoformat(), "said": "Better, not yet there"}
                ]
            },
        )
        _press(ctx, ImprovementPlan, "to_review", plan)
        _press(
            ctx,
            ImprovementPlan,
            "longer",
            plan,
            reason="Two weeks more",
            values={"new_end": (today + timedelta(days=14)).isoformat()},
        )
        _press(ctx, ImprovementPlan, "to_review", plan)
    with cast.acting("leader", "team_lead") as ctx:
        _write(ctx, "improvement_plan", plan, {"result_note": "Sheets on time"})
        _press(ctx, ImprovementPlan, "improve", plan)
        _press(ctx, ImprovementPlan, "close", plan)

    # the final talk, the reward note, the round done
    with cast.acting("leader", "team_lead") as ctx:
        _press(
            ctx,
            Appraisal,
            "complete",
            appraisal,
            values={"held_on": today.isoformat()},
        )
    with cast.acting("hr", "hr_manager") as ctx:
        _write(ctx, "appraisal", appraisal, {"reward_note": "No change this time"})
        _press(ctx, AppraisalRound, "finish", round_)
    with cast.outside(OWN, worker) as ctx:
        shown = kind("appraisal").own_record(ctx, UUID(appraisal))
        figures = dict(shown.figures)
        # 60% of 3 and 40% of 2
        assert Decimal(figures["Result"]) == Decimal("2.6"), figures

    # the scorecard of the quarter, made final, and seen under "My scorecards"
    with cast.acting("leader", "team_lead") as ctx:
        card = _new(
            ctx,
            "scorecard",
            {
                "employee_id": who,
                "from_day": today.isoformat(),
                "until_day": later.isoformat(),
                "period_name": f"Quarter {run}",
                "summary": "",
            },
            {
                "scorecard_row": [
                    {
                        "view": "work",
                        "measure": "Visits closed",
                        "target": "20",
                        "result": "20",
                        "weight": "50",
                    },
                    {
                        "view": "customer",
                        "measure": "Rating",
                        "target": "5",
                        "result": "4",
                        "weight": "50",
                    },
                ]
            },
        )
        _press(ctx, Scorecard, "finalise", card)
    with cast.outside(OWN, worker) as ctx:
        sees(ctx, "scorecard", card)

    # the weekly meeting report
    with cast.acting("leader", "team_lead") as ctx:
        report = _new(
            ctx,
            "meeting_report",
            {
                "head_id": lead,
                "made_by_id": lead,
                "week": str(today.isocalendar().week),
                "discussed": "Made-up week",
            },
            {
                "meeting_attendee": [{"employee_id": who, "presence": "present"}],
                "meeting_todo": [{"what": "Order splice trays", "who_id": who}],
            },
        )
        todo = str(
            ctx.db.scalars(
                select(MeetingTodo.id).where(MeetingTodo.report_id == UUID(report))
            ).one()
        )
        _press(ctx, MeetingTodo, "done", todo)
        _press(ctx, MeetingReport, "submit", report)
        assert _status(ctx, MeetingReport, report) == "submitted"
    raise Missing(
        "manage performance, not fully played:\n"
        + "\n".join(
            (
                gap(
                    "performance",
                    "goals and scorecards are of one person: none is of a department",
                ),
            )
        )
    )


@pytest.mark.journey("E52", part=True)
def test_a_goal_counts_no_less_than_its_target(cast: Cast) -> None:
    """D-2471: a value beyond which no more counts, first short of the target,
    then beyond it; the value reached is past both."""
    held = Held()
    key = f"walk:{held.run}"
    cast.hired("hr", "hr_manager")
    reporting_line(
        cast, held, f"{key}:line", ("worker", "staff"), ("leader", "team_lead")
    )
    with cast.acting("hr", "hr_manager") as ctx:
        today = ctx.now.date()
    typed = {
        "employee_id": held.ids["line:worker:employee"],
        "name": f"Visits {held.run[:8]}",
        "from_day": today.isoformat(),
        "until_day": (today + timedelta(days=90)).isoformat(),
        "target": "100",
        "best": "80",
    }
    with (
        refused_saying("lies before the target"),
        cast.acting("hr", "hr_manager") as ctx,
    ):
        _new(ctx, "goal", typed)
    with cast.acting("hr", "hr_manager") as ctx:
        goal = _new(ctx, "goal", typed | {"best": "120"})
        _press(ctx, Goal, "start", goal)
    with cast.acting("leader", "team_lead") as ctx:
        _press(
            ctx,
            Goal,
            "record_value",
            goal,
            values={"value_date": today.isoformat(), "value": "140"},
        )
    with cast.acting("leader", "team_lead") as ctx:
        row = ctx.db.get(Goal, UUID(goal))
        assert (row.score, str(row.status)) == (Decimal("120"), "achieved")
