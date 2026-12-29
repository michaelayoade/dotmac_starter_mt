"""One person's appraisal in a round: self-assessment, the leader's review, the
final talk. People judge people: the scores are given by the employee and the
leader, the totals are plain sums with the weights and show how they were made.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

import sqlalchemy as sa
from dotmac_kernel.datasets import OWN, Use
from dotmac_kernel.display import company_day
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    THROUGH_PARENT,
    Record,
    action,
    choice,
    day,
    flag,
    kept,
    kind,
    lets_go,
    link,
    none,
    quantity,
    removed_only,
    shown_to,
    steps,
    text,
    whole,
)
from dotmac_kernel.doctype_resource import OwnDetail, OwnTable
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.history_rights import history_unnamed
from dotmac_kernel.lists import ListContext
from dotmac_kernel.record_actions import Act, Step
from dotmac_kernel.record_kind import action as other_action
from dotmac_kernel.records import EntriesSection, Entry
from dotmac_kernel.settings_resolver import resolve
from dotmac_people import staff_seen
from sqlalchemy.orm import Mapped

from dotmac_performance.asks import anybody, ask, words
from dotmac_performance.lists import (
    FOUND,
    PAGE,
    PICKED,
    SCHEMA,
    department,
    employee,
)
from dotmac_performance.notices import FEEDBACK, RELEASED, tell
from dotmac_performance.settings import (
    CALIBRATION,
    FEWEST_AT_LEAST,
    FEWEST_UNNAMED,
    RATING_NAMES,
)
from dotmac_performance.team import is_me, may_for

READ = "performance.appraisal.read"
CHANGE = "performance.appraisal.change"
#: Who gave anonymous feedback, and every row of it: HR.
NAMES = "performance.feedback.names"

#: What only the employee writes.
SELF_FIELDS = ("self_summary", "achievements", "difficulties", "wishes")
SELF_LINE = ("result", "self_mark", "self_words")
_MARKS = ("self_mark", "manager_score", "final_score")


class AppraisalStatus(StrEnum):
    DRAFT = "draft"
    SELF = "self_assessment"
    MANAGER = "manager_review"
    TALK = "final_talk"
    COMPLETED = "completed"
    CANCELLED = "cancelled"


class FeedbackKind(StrEnum):
    PEER = "peer"
    REPORT = "report"
    OTHER = "other"


class FeedbackStatus(StrEnum):
    ASKED = "asked"
    SENT = "sent"


def _step(code: str, label: str, start: Any, to: str, **more: Any) -> Any:
    return action(code, label, right=CHANGE, from_states=start, to=to, **more)


def _own_side(*names: str) -> dict[str, tuple[str, ...]]:
    return {name: ("self_assessment",) for name in names}


class Appraisal(Record):
    __tablename__ = "appraisals"
    __table_args__ = (
        sa.UniqueConstraint(
            "tenant_id", "round_id", "employee_id", name="uq_appraisals_once"
        ),
        sa.Index("ix_appraisals_employee", "tenant_id", "employee_id"),
        {"schema": SCHEMA},
    )
    __kind__ = kind(
        "appraisal",
        "Appraisal",
        read=READ,
        change=CHANGE,
        title="employee_name",
        lifecycle=steps(
            "status",
            start="draft",
            running=("self_assessment", "manager_review", "final_talk"),
            may_start=("self_assessment",),
            open={
                **_own_side(*SELF_FIELDS),
                "reviewer_id": ("self_assessment", "manager_review"),
                "manager_summary": ("manager_review",),
                "advice": ("manager_review", "final_talk"),
                "reward_note": ("manager_review", "final_talk", "completed"),
                "talk_notes": ("final_talk",),
                "lines:appraisal_area": (
                    "self_assessment",
                    "manager_review",
                    "final_talk",
                ),
            },
            actions=(
                _step(
                    "start",
                    "Start",
                    ("draft",),
                    "self_assessment",
                    undone_by="cancel",
                ),
                _step(
                    "send_self",
                    "Send my self-assessment",
                    ("self_assessment",),
                    "manager_review",
                    undone_by=(
                        "can't be undone, because what was handed to the "
                        "reviewer stays handed in"
                    ),
                ),
                _step(
                    "skip_self",
                    "Go on without the self-assessment",
                    ("self_assessment",),
                    "manager_review",
                    reason=True,
                    follows=("round_review",),
                    undone_by=(
                        "can't be undone, because the appraisal has moved on "
                        "to the reviewer"
                    ),
                ),
                _step(
                    "send_review",
                    "Send the review",
                    ("manager_review",),
                    "final_talk",
                    undone_by="back",
                ),
                _step(
                    "back",
                    "Back to the review",
                    ("final_talk",),
                    "manager_review",
                    reason=True,
                    undone_by="send_review",
                ),
                _step(
                    "complete",
                    "Complete",
                    ("final_talk",),
                    "completed",
                    ask={"held_on": day("Final talk on")},
                    undone_by=(
                        "can't be undone, because a completed appraisal stays "
                        "as the record of it"
                    ),
                ),
                lets_go(
                    _step(
                        "cancel",
                        "Cancel",
                        ("draft", "self_assessment", "manager_review", "final_talk"),
                        "cancelled",
                        reason=True,
                        undone_by=(
                            "can't be undone, because a new appraisal is made instead"
                        ),
                    )
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        shown=(
            shown_to(
                "staff",
                account="employee_id",
                fields=(
                    "employee_name",
                    "round_name",
                    "status",
                    "highest",
                    "self_date",
                    "self_score",
                    *SELF_FIELDS,
                ),
                changes=SELF_FIELDS,
                actions=("send_self",),
                only={
                    "status": (
                        "self_assessment",
                        "manager_review",
                        "final_talk",
                        "completed",
                    )
                },
                named="My appraisal",
            ),
        ),
        ends=kept("An appraisal is completed or cancelled; it stays."),
    )

    employee_id: Mapped[UUID] = employee("Staff member", PICKED)
    employee_name: Mapped[str] = text("Name", 200, uses=FOUND)
    department_id: Mapped[UUID | None] = department("Department then", PICKED)
    round_id: Mapped[UUID] = link("appraisal_round", "Round", uses=PICKED)
    round_name: Mapped[str] = text("Round name", 160, uses=PAGE)
    template_id: Mapped[UUID] = link("appraisal_template", "Template", uses=Use.PAGE)
    reviewer_id: Mapped[UUID | None] = employee("Reviewer", PICKED | Use.CHANGE)
    highest: Mapped[int] = whole("Highest score", uses=Use.PAGE)
    self_date: Mapped[date | None] = day("Self-assessment sent", uses=Use.PAGE)
    self_score: Mapped[Decimal | None] = quantity("Own result", uses=PAGE)
    self_summary: Mapped[str | None] = text("Summary", uses=Use.PAGE | Use.CHANGE)
    achievements: Mapped[str | None] = text("Achievements", uses=Use.PAGE | Use.CHANGE)
    difficulties: Mapped[str | None] = text("Difficulties", uses=Use.PAGE | Use.CHANGE)
    wishes: Mapped[str | None] = text("Wishes to learn", uses=Use.PAGE | Use.CHANGE)
    manager_date: Mapped[date | None] = day("Review sent", uses=Use.PAGE)
    manager_score: Mapped[Decimal | None] = quantity("Leader's result", uses=PAGE)
    manager_summary: Mapped[str | None] = text(
        "Leader's summary", uses=Use.PAGE | Use.CHANGE
    )
    advice: Mapped[str | None] = text("Advice", uses=Use.PAGE | Use.CHANGE)
    talk_date: Mapped[date | None] = day("Final talk held", uses=Use.PAGE)
    talk_notes: Mapped[str | None] = text(
        "Notes of the final talk", uses=Use.PAGE | Use.CHANGE
    )
    final_score: Mapped[Decimal | None] = quantity("Result", uses=PICKED)
    rating: Mapped[int | None] = whole("Rating", uses=PICKED)
    rating_label: Mapped[str | None] = text("Rating name", 80, uses=PICKED)
    working: Mapped[str | None] = text("How the result is made", uses=Use.PAGE)
    reward_note: Mapped[str | None] = text(
        "Reward or pay note (done in payroll by a person)",
        uses=Use.PAGE | Use.CHANGE,
    )
    done_on: Mapped[date | None] = day("Completed on", uses=PICKED)
    status: Mapped[str] = choice("Status", AppraisalStatus, uses=PICKED)


class AppraisalArea(Record):
    __tablename__ = "appraisal_areas"
    __table_args__ = (
        sa.UniqueConstraint(
            "tenant_id", "appraisal_id", "line", name="uq_appraisal_areas_line"
        ),
        {"schema": SCHEMA},
    )
    __kind__ = kind(
        "appraisal_area",
        "Result area of an appraisal",
        read="performance.appraisal_area.read",
        change=CHANGE,
        lifecycle=none("its appraisal's"),
        sees=THROUGH_PARENT,
        parent="appraisal_id",
        line="line",
        numbered=True,
        title="area_name",
        shown=(
            shown_to(
                "staff",
                fields=(
                    "appraisal_id",
                    "line",
                    "area_name",
                    "weight",
                    *SELF_LINE,
                ),
                changes=SELF_LINE,
            ),
        ),
        ends=removed_only("when its appraisal is changed, while areas may be"),
    )

    appraisal_id: Mapped[UUID] = link("appraisal", "Appraisal", uses=PAGE)
    line: Mapped[int] = whole("Line", uses=PAGE)
    result_area_id: Mapped[UUID] = link("result_area", "Result area", uses=Use.PAGE)
    area_name: Mapped[str] = text("Area", 160, uses=PAGE)
    weight: Mapped[Decimal] = quantity("Weight", uses=PAGE)
    goal_id: Mapped[UUID | None] = link("goal", "Goal", uses=Use.PAGE | Use.CHANGE)
    result: Mapped[str | None] = text("What was done", uses=PAGE | Use.CHANGE)
    self_mark: Mapped[Decimal | None] = quantity("Own score", uses=PAGE | Use.CHANGE)
    self_words: Mapped[str | None] = text("Own words", uses=Use.PAGE | Use.CHANGE)
    manager_score: Mapped[Decimal | None] = quantity(
        "Leader's score", uses=PAGE | Use.CHANGE
    )
    manager_words: Mapped[str | None] = text(
        "Leader's words", uses=Use.PAGE | Use.CHANGE
    )
    final_score: Mapped[Decimal | None] = quantity(
        "Final score (empty: the leader's)", uses=Use.PAGE | Use.CHANGE
    )


class AppraisalFeedback(Record):
    __tablename__ = "appraisal_feedback"
    __table_args__ = (
        sa.UniqueConstraint(
            "tenant_id",
            "appraisal_id",
            "from_employee_id",
            name="uq_appraisal_feedback_once",
        ),
        {"schema": SCHEMA},
    )
    __kind__ = kind(
        "appraisal_feedback",
        "Feedback",
        read=NAMES,
        change=NAMES,
        title="about",
        lifecycle=steps(
            "status",
            start="asked",
            running=("asked",),
            actions=(
                action(
                    "send",
                    "Send",
                    right=NAMES,
                    from_states=("asked",),
                    to="sent",
                    undone_by="can't be undone, because what was sent has been read",
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        shown=(
            shown_to(
                "staff",
                account="from_employee_id",
                fields=(
                    "about",
                    "relation",
                    "score",
                    "strong_points",
                    "better",
                    "remarks",
                    "anonymous",
                    "status",
                ),
                changes=("score", "strong_points", "better", "remarks"),
                actions=("send",),
                named="Feedback I give",
            ),
        ),
        ends=kept("What was said about somebody's work."),
    )

    about: Mapped[str] = text("About", 200, uses=FOUND)
    appraisal_id: Mapped[UUID] = link("appraisal", "Appraisal", uses=Use.PAGE)
    from_employee_id: Mapped[UUID] = employee("From", PICKED)
    relation: Mapped[str] = choice("Kind", FeedbackKind, uses=PICKED)
    score: Mapped[Decimal | None] = quantity("Score", uses=PAGE | Use.CHANGE)
    strong_points: Mapped[str | None] = text(
        "Strong points", uses=Use.PAGE | Use.CHANGE
    )
    better: Mapped[str | None] = text("Could be better", uses=Use.PAGE | Use.CHANGE)
    remarks: Mapped[str | None] = text("Remarks", uses=Use.PAGE | Use.CHANGE)
    anonymous: Mapped[bool] = flag("Anonymous", False, uses=PAGE)
    status: Mapped[str] = choice("Status", FeedbackStatus, uses=PICKED)


# Who answered without a name is masked in the history, for everybody.
history_unnamed(
    AppraisalFeedback.__table__,  # type: ignore[arg-type]
    named=lambda tenant_id: sa.select(AppraisalFeedback.id).where(
        AppraisalFeedback.tenant_id == tenant_id,
        AppraisalFeedback.anonymous.is_(False),
    ),
)


# ── Scores and totals ───────────────────────────────────────────────────────


def total(pairs: Sequence[tuple[Decimal, Decimal]]) -> tuple[Decimal, str]:
    """The sum of score times weight (weights make 100), and how it was made."""
    made = sum((score * weight for weight, score in pairs), Decimal(0)) / 100
    working = " + ".join(f"{weight:f}% x {score:f}" for weight, score in pairs)
    return made.quantize(Decimal("0.01"), ROUND_HALF_UP), working


def rating_of(score: Decimal, highest: int, names: str) -> tuple[int, str]:
    """The place of the result on the scale, one of the names, lowest first."""
    said = [name.strip() for name in names.split(",") if name.strip()]
    if not said or highest < 1:
        return 0, ""
    place = int((score * len(said) / highest).quantize(Decimal(1), ROUND_HALF_UP))
    place = max(1, min(place, len(said)))
    return place, said[place - 1]


def _areas(db: Any, row: Any) -> list[AppraisalArea]:
    return list(
        db.scalars(
            sa.select(AppraisalArea)
            .where(
                AppraisalArea.tenant_id == row.tenant_id,
                AppraisalArea.appraisal_id == row.id,
            )
            .order_by(AppraisalArea.line)
        )
    )


def _missing(row: Appraisal, column: str, whose: str) -> str | None:
    db = sa.orm.object_session(row)
    assert db is not None
    if any(getattr(area, column) is None for area in _areas(db, row)):
        return f"Every result area needs {whose} score."
    return None


def _no_own(locked: Any, row: Appraisal) -> str | None:
    db = sa.orm.object_session(row)
    assert db is not None
    seen = staff_seen(row.tenant_id).subquery()
    person = db.scalar(sa.select(seen.c.person_id).where(seen.c.id == row.employee_id))
    if person is None or str(person) != str(locked.actor_id):
        return "Only the person sends their own self-assessment."
    return _missing(row, "self_mark", "your own")


def _no_review(locked: Any, row: Appraisal) -> str | None:
    return _missing(row, "manager_score", "the leader's")


def _not_compared(locked: Any, row: Appraisal) -> str | None:
    db = sa.orm.object_session(row)
    assert db is not None
    # here, not at the top: plans name the appraisal they come from
    from dotmac_performance.plans import unsettled_plan

    if unsettled_plan(db, row.tenant_id, row.id):
        return "Its improvement plan is not settled yet."
    if not resolve(db, CALIBRATION, tenant_id=row.tenant_id):
        return None
    from dotmac_performance.rounds import AppraisalRound

    round_ = db.get(AppraisalRound, row.round_id)
    if round_ is not None and round_.status in ("calibration", "done"):
        return None
    return "The round's results are not compared yet."


def _sum(row: Appraisal, column: str) -> tuple[Decimal, str]:
    db = sa.orm.object_session(row)
    assert db is not None
    return total([(area.weight, getattr(area, column)) for area in _areas(db, row)])


def _send_self(locked: Any, row: Appraisal, value: Act, now: datetime) -> list[Any]:
    row.self_score, _ = _sum(row, "self_mark")
    row.self_date = company_day(sa.orm.object_session(row), row.tenant_id, now)
    return []


def _send_review(locked: Any, row: Appraisal, value: Act, now: datetime) -> list[Any]:
    db = sa.orm.object_session(row)
    assert db is not None
    row.manager_score, _ = _sum(row, "manager_score")
    row.manager_date = company_day(sa.orm.object_session(row), row.tenant_id, now)
    from dotmac_performance.plans import draft_plan

    draft_plan(db, row, company_day(sa.orm.object_session(row), row.tenant_id, now))
    if not resolve(db, CALIBRATION, tenant_id=row.tenant_id):
        tell(
            db,
            row.tenant_id,
            RELEASED,
            row.employee_id,
            f"{row.id}:{row.manager_date}",
            round=row.round_name,
        )
    return []


def _complete(locked: Any, row: Appraisal, value: Act, now: datetime) -> list[Any]:
    db = sa.orm.object_session(row)
    assert db is not None
    for area in _areas(db, row):
        if area.final_score is None:
            area.final_score = area.manager_score
    db.flush()
    row.final_score, row.working = _sum(row, "final_score")
    names = resolve(db, RATING_NAMES, tenant_id=row.tenant_id)
    row.rating, row.rating_label = rating_of(row.final_score, row.highest, names)
    held = value.values.get("held_on")
    row.talk_date = (
        date.fromisoformat(str(held))
        if held
        else company_day(sa.orm.object_session(row), row.tenant_id, now)
    )
    row.done_on = company_day(sa.orm.object_session(row), row.tenant_id, now)
    if resolve(db, CALIBRATION, tenant_id=row.tenant_id):
        tell(
            db,
            row.tenant_id,
            RELEASED,
            row.employee_id,
            f"{row.id}:{row.done_on}",
            round=row.round_name,
        )
    return []


def _plan_model() -> type:
    from dotmac_performance.plans import ImprovementPlan

    return ImprovementPlan


APPRAISAL_STEPS: dict[str, Step] = {
    "send_self": Step(blocked=_no_own, rule=_send_self),
    "send_review": Step(writes=(_plan_model(),), blocked=_no_review, rule=_send_review),
    "complete": Step(blocked=_not_compared, rule=_complete),
}


# ── Who may write what ──────────────────────────────────────────────────────


def _refuse(text_: str) -> None:
    raise ConflictError(text_, code="blocked")


def _may_judge(ctx: ListContext, row: Appraisal) -> None:
    """The reviewer named, a leader above, or who works on everybody's; never
    the employee."""
    if is_me(ctx, row.employee_id):
        _refuse("You don't judge your own appraisal.")
    if row.reviewer_id is None or not is_me(ctx, row.reviewer_id):
        may_for(ctx, row.employee_id)


def _may_write(
    ctx: ListContext, row: Appraisal, changed: Mapping[str, Any], own: tuple[str, ...]
) -> None:
    """The employee writes their own side and nothing else; nobody else
    writes it."""
    if ctx.audience == OWN or is_me(ctx, row.employee_id):
        if ctx.audience != OWN or set(changed) - set(own):
            _refuse("You write your own side, under My appraisal.")
        if row.status != AppraisalStatus.SELF.value:
            _refuse("Your self-assessment is sent already.")
        return
    _may_judge(ctx, row)
    if set(changed) & set(own):
        _refuse("Only the employee writes this.")


def _changed(row: Any, values: Mapping[str, Any]) -> dict[str, Any]:
    return {
        name: value
        for name, value in values.items()
        if getattr(row, name) != value
        and not (value == "" and getattr(row, name) is None)
    }


def _within(row: Appraisal, values: Mapping[str, Any]) -> None:
    for name in (*_MARKS, "score"):
        value = values.get(name)
        if value is not None and not 0 <= Decimal(value) <= row.highest:
            _refuse(f"A score is from 0 to {row.highest}.")


def change_appraisal(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    row = ctx.db.get(Appraisal, record_id, with_for_update=True)
    assert row is not None
    changed = _changed(row, values)
    _may_write(ctx, row, changed, SELF_FIELDS)
    if "reviewer_id" in changed:
        row.reviewer_id = changed["reviewer_id"]
    if "self_summary" in changed:
        row.self_summary = changed["self_summary"]
    if "achievements" in changed:
        row.achievements = changed["achievements"]
    if "difficulties" in changed:
        row.difficulties = changed["difficulties"]
    if "wishes" in changed:
        row.wishes = changed["wishes"]
    if "manager_summary" in changed:
        row.manager_summary = changed["manager_summary"]
    if "advice" in changed:
        row.advice = changed["advice"]
    if "talk_notes" in changed:
        row.talk_notes = changed["talk_notes"]
    if "reward_note" in changed:
        row.reward_note = changed["reward_note"]


def change_area(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    area = ctx.db.get(AppraisalArea, record_id, with_for_update=True)
    assert area is not None
    row = ctx.db.get(Appraisal, area.appraisal_id, with_for_update=True)
    assert row is not None
    changed = _changed(area, values)
    _may_write(ctx, row, changed, SELF_LINE)
    _within(row, changed)
    if {"manager_score", "manager_words"} & set(changed):
        if row.status != "manager_review":
            _refuse("The review is written while it is with the leader.")
    if "final_score" in changed and row.status != "final_talk":
        _refuse("A final score is set at the final talk.")
    if "goal_id" in changed:
        area.goal_id = changed["goal_id"]
    if "result" in changed:
        area.result = changed["result"]
    if "self_mark" in changed:
        area.self_mark = changed["self_mark"]
    if "self_words" in changed:
        area.self_words = changed["self_words"]
    if "manager_score" in changed:
        area.manager_score = changed["manager_score"]
    if "manager_words" in changed:
        area.manager_words = changed["manager_words"]
    if "final_score" in changed:
        area.final_score = changed["final_score"]


def change_feedback(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    row = ctx.db.get(AppraisalFeedback, record_id, with_for_update=True)
    assert row is not None
    if not is_me(ctx, row.from_employee_id):
        _refuse("Only who was asked writes this feedback.")
    if row.status != FeedbackStatus.ASKED.value:
        _refuse("This feedback is sent already.")
    appraisal = ctx.db.get(Appraisal, row.appraisal_id)
    assert appraisal is not None
    _within(appraisal, values)
    if "score" in values:
        row.score = values["score"]
    if "strong_points" in values:
        row.strong_points = values["strong_points"]
    if "better" in values:
        row.better = values["better"]
    if "remarks" in values:
        row.remarks = values["remarks"]


# ── Feedback by others ──────────────────────────────────────────────────────


def _ask_feedback(ctx: ListContext, record_id: UUID | str, values: Any) -> None:
    row = ctx.db.get(Appraisal, UUID(str(record_id)), with_for_update=True)
    if row is None or row.tenant_id != ctx.tenant_id:
        _refuse("This record was not found.")
    assert row is not None
    _may_judge(ctx, row)
    if row.status not in ("self_assessment", "manager_review"):
        _refuse("Feedback is asked before the final talk.")
    who = UUID(str(values["colleague"]))
    if who == row.employee_id:
        _refuse("Ask somebody else.")
    if ctx.db.scalar(
        sa.select(AppraisalFeedback.id).where(
            AppraisalFeedback.tenant_id == ctx.tenant_id,
            AppraisalFeedback.appraisal_id == row.id,
            AppraisalFeedback.from_employee_id == who,
        )
    ):
        # answered like a new ask: a refusal would tell who was asked
        return
    new = uuid4()
    ctx.db.add(
        AppraisalFeedback(
            id=new,
            tenant_id=ctx.tenant_id,
            appraisal_id=row.id,
            from_employee_id=who,
            about=f"{row.employee_name} ({row.round_name})",
            relation=str(values["relation_to"]),
            anonymous=str(values.get("unnamed") or "") in ("on", "true", "True", "1"),
            status=FeedbackStatus.ASKED.value,
        )
    )
    ctx.db.flush()
    tell(
        ctx.db,
        ctx.tenant_id,
        FEEDBACK,
        who,
        str(new),
        name=row.employee_name,
    )


ASK_FEEDBACK = other_action(
    "ask_feedback",
    words("action.ask_feedback", "Ask a colleague for feedback"),
    CHANGE,
    _ask_feedback,
    ask=(
        ask(
            "colleague",
            "Colleague",
            "select",
            options=anybody,
            help=words(
                "help.feedback",
                "Shown to the leader and HR, never to the employee. Without a "
                "name, nobody sees who wrote it, and such answers are read only "
                "once enough of them are in. You will know whom you asked.",
            ),
        ),
        ask(
            "relation_to",
            "Kind",
            "select",
            options=(
                ("peer", words("value.peer", "Peer")),
                ("report", words("value.report", "Reports to them")),
                ("other", words("value.other", "Other")),
            ),
        ),
        ask("unnamed", "Anonymous (nobody sees the name)", "checkbox", required=False),
    ),
)


def _feedback(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    """What colleagues said. An answer without a name shows no name, no time of
    its own and no place in the order of asking, and only once it is given."""
    appraisal = ctx.db.get(Appraisal, UUID(record_id))
    if appraisal is None or appraisal.tenant_id != ctx.tenant_id:
        return []
    if is_me(ctx, appraisal.employee_id):  # about oneself: nobody, ever
        return []
    query = sa.select(AppraisalFeedback).where(
        AppraisalFeedback.tenant_id == ctx.tenant_id,
        AppraisalFeedback.appraisal_id == appraisal.id,
    )
    # without a name, whoever asks: a number, and words only once enough are in
    sent = AppraisalFeedback.status == FeedbackStatus.SENT.value
    unnamed = query.where(AppraisalFeedback.anonymous.is_(True))
    given, waiting = (
        int(ctx.db.scalar(sa.select(sa.func.count()).select_from(one.subquery())) or 0)
        for one in (unnamed.where(sent), unnamed.where(~sent))
    )
    fewest = max(
        FEWEST_AT_LEAST,
        resolve(ctx.db, FEWEST_UNNAMED, tenant_id=ctx.tenant_id),
    )
    # in whole groups only, the earliest first: a late answer never stands alone
    together = given - given % fewest
    first = (
        unnamed.where(sent)
        .with_only_columns(AppraisalFeedback.id)
        .order_by(AppraisalFeedback.updated_at, AppraisalFeedback.id)
        .limit(together)
    )
    query = query.where(
        sa.or_(AppraisalFeedback.anonymous.is_(False), AppraisalFeedback.id.in_(first))
    )
    # by the random id, never by when somebody was asked or answered
    rows = ctx.db.scalars(
        query.order_by(AppraisalFeedback.id).offset(offset).limit(limit)
    )
    found = []
    said_of_them = []
    if waits := given - together:
        said_of_them.append(f"{waits} given, shown once {fewest} can be shown together")
    if waiting:
        said_of_them.append(f"{waiting} asked, not answered")
    if said_of_them and not offset:
        said = ". ".join(said_of_them)
        found.append(Entry("unnamed", appraisal.created_at, "Without a name", said))
    for row in rows:
        if row.anonymous:
            who = "Without a name"
        else:
            seen = staff_seen(ctx.tenant_id).subquery()
            name = ctx.db.scalar(
                sa.select(seen.c.name).where(seen.c.id == row.from_employee_id)
            )
            who = str(name or "")
        if row.status != FeedbackStatus.SENT.value:
            said = "Asked, not answered"
        else:
            parts = (
                None if row.score is None else f"Score {row.score:f}",
                row.strong_points,
                row.better,
                row.remarks,
            )
            said = " / ".join(part for part in parts if part)
        when = appraisal.created_at if row.anonymous else row.updated_at
        found.append(Entry(str(row.id), when, who, said))
    return found


def hidden_history(db: Any, tenant_id: UUID, person_id: UUID) -> Any:
    """The history entries this person never reads: who wrote about them."""
    seen = staff_seen(tenant_id).subquery()
    ids = db.scalars(
        sa.select(AppraisalFeedback.id)
        .join(Appraisal, Appraisal.id == AppraisalFeedback.appraisal_id)
        .join(seen, seen.c.id == Appraisal.employee_id)
        .where(
            AppraisalFeedback.tenant_id == tenant_id,
            seen.c.person_id == person_id,
        )
    )
    found = {str(one) for one in ids}
    table = AppraisalFeedback.__table__
    # a row's own lines and a command's name the record two ways
    return {table.fullname: found, table.name: found}


FEEDBACK_SECTION = EntriesSection(
    "feedback",
    words("section.feedback", "Feedback"),
    _feedback,
    add=("ask_feedback",),
)


# ── The employee's own page ─────────────────────────────────────────────────


def released(db: Any, row: Appraisal) -> bool:
    """Whether the employee may read the leader's words."""
    if row.status == AppraisalStatus.COMPLETED.value:
        return True
    return row.status == AppraisalStatus.TALK.value and not resolve(
        db, CALIBRATION, tenant_id=row.tenant_id
    )


def own_appraisal(ctx: ListContext, record_id: UUID) -> OwnDetail:
    """The leader's words and the result, once released."""
    row = ctx.db.get(Appraisal, record_id)
    if row is None or not released(ctx.db, row):
        return OwnDetail()
    said = (
        ("Leader's result", row.manager_score),
        ("Leader's summary", row.manager_summary),
        ("Advice", row.advice),
        ("Notes of the final talk", row.talk_notes),
        ("Result", row.final_score),
        ("Rating", row.rating_label),
        ("How the result is made", row.working),
    )
    lines = tuple(
        (
            area.area_name,
            "" if area.manager_score is None else f"{area.manager_score:f}",
            area.manager_words or "",
            "" if area.final_score is None else f"{area.final_score:f}",
        )
        for area in _areas(ctx.db, row)
    )
    return OwnDetail(
        figures=tuple(
            (label, f"{value:f}" if isinstance(value, Decimal) else str(value))
            for label, value in said
            if value not in (None, "")
        ),
        tables=(
            OwnTable(
                "The leader's review",
                ("Area", "Score", "Words", "Final"),
                lines,
            ),
        ),
    )


def counted_goal(db: Any, tenant_id: UUID, goal_id: UUID) -> bool:
    """Whether a completed appraisal has this goal among its areas."""
    return (
        db.scalar(
            sa.select(AppraisalArea.id)
            .join(Appraisal, Appraisal.id == AppraisalArea.appraisal_id)
            .where(
                AppraisalArea.tenant_id == tenant_id,
                AppraisalArea.goal_id == goal_id,
                Appraisal.status == "completed",
            )
            .limit(1)
        )
        is not None
    )


__all__ = [
    "APPRAISAL_STEPS",
    "ASK_FEEDBACK",
    "FEEDBACK_SECTION",
    "Appraisal",
    "AppraisalArea",
    "AppraisalFeedback",
    "change_appraisal",
    "change_area",
    "change_feedback",
    "own_appraisal",
    "rating_of",
    "released",
    "total",
]
