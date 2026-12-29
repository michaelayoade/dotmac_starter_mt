"""Improvement plans and scorecards. A low result makes a plan only where the
company switched that on, and then only a draft for the leader."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

import sqlalchemy as sa
from dotmac_kernel.datasets import Use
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
    restricted,
    shown_to,
    steps,
    text,
    whole,
)
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.needs import must
from dotmac_kernel.record_actions import Act, Step
from dotmac_kernel.record_numbers import numbered
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy.orm import Mapped, Session

from dotmac_performance.goals import percent_of_target
from dotmac_performance.lists import (
    PAGE,
    PICKED,
    SCHEMA,
    WRITTEN,
    View,
    employee,
)
from dotmac_performance.settings import LOW_SCORE_PERCENT, LOW_SCORE_PLAN
from dotmac_performance.team import asked_leader, is_me, may_for

PLAN_READ = "performance.improvement_plan.read"
PLAN_CHANGE = "performance.improvement_plan.change"
CARD_READ = "performance.scorecard.read"
CARD_CHANGE = "performance.scorecard.change"
#: Who sees that health is a cause.
HEALTH = "performance.health.read"
#: A plan still to be settled: its appraisal can't be completed.
UNSETTLED = ("draft", "active", "review", "longer")


class PlanStatus(StrEnum):
    DRAFT = "draft"
    ACTIVE = "active"
    REVIEW = "review"
    LONGER = "longer"
    IMPROVED = "improved"
    ESCALATED = "escalated"
    CLOSED = "closed"


class Cause(StrEnum):
    SKILLS = "skills"
    TOOLS = "tools"
    WORKLOAD = "workload"
    CONDUCT = "conduct"
    PERSONAL = "personal"
    OTHER = "other"


class CardStatus(StrEnum):
    DRAFT = "draft"
    FINAL = "final"


def _step(code: str, label: str, start: Any, to: str, **more: Any) -> Any:
    return action(code, label, right=PLAN_CHANGE, from_states=start, to=to, **more)


class ImprovementPlan(Record):
    __tablename__ = "improvement_plans"
    __table_args__ = (
        sa.CheckConstraint("until_day >= from_day", name="ck_improvement_plans_period"),
        sa.Index("ix_improvement_plans_employee", "tenant_id", "employee_id"),
        {"schema": SCHEMA},
    )
    __kind__ = kind(
        "improvement_plan",
        "Improvement plan",
        read=PLAN_READ,
        change=PLAN_CHANGE,
        title="number",
        # evidence with the matter, while it is open
        files=("draft", "active", "review", "longer"),
        lifecycle=steps(
            "status",
            start="draft",
            running=UNSETTLED,
            open={
                "help_given": ("active", "review", "longer"),
                "result_note": ("review",),
                "lines:improvement_review": ("active", "review", "longer"),
            },
            actions=(
                _step(
                    "activate",
                    "Start the plan",
                    ("draft",),
                    "active",
                    undone_by=(
                        "can't be undone, because an active plan is taken to "
                        "review and closed, not made a draft again"
                    ),
                ),
                _step(
                    "to_review",
                    "Review",
                    ("active", "longer"),
                    "review",
                    undone_by="longer",
                ),
                _step(
                    "longer",
                    "Give more time",
                    ("review",),
                    "longer",
                    reason=True,
                    ask={"new_end": day("Until")},
                    undone_by="to_review",
                ),
                _step(
                    "improve",
                    "Improved",
                    ("review",),
                    "improved",
                    undone_by=(
                        "can't be undone, because the outcome of the review is kept"
                    ),
                ),
                _step(
                    "escalate",
                    "Escalate",
                    ("review",),
                    "escalated",
                    reason=True,
                    undone_by=(
                        "can't be undone, because the outcome of the review is kept"
                    ),
                ),
                lets_go(
                    _step(
                        "close",
                        "Close",
                        ("improved", "escalated"),
                        "closed",
                        undone_by="can't be undone, because a new plan is made instead",
                    )
                ),
                lets_go(
                    _step(
                        "drop",
                        "Drop the draft",
                        ("draft",),
                        "closed",
                        reason=True,
                        undone_by="can't be undone, because a new plan is made instead",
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
                    "number",
                    "from_day",
                    "until_day",
                    "concern",
                    "cause",
                    "help_given",
                    "longer_until",
                    "longer_why",
                    "result_note",
                    "result_on",
                    "status",
                ),
                only={"status": tuple(s.value for s in PlanStatus if s != "draft")},
                named="My improvement plan",
            ),
        ),
        must=(must("lines:improvement_item", at="activate", checked_in_code=True),),
        never_from_file=(
            "Written with the person on their page. Nobody has a file of these."
        ),
        ends=kept("A plan is closed or dropped; it stays."),
    )

    number: Mapped[str] = numbered("Number", series="improvement_plan", prefix="PIP")
    employee_id: Mapped[UUID] = employee("Staff member", PICKED | Use.CREATE)
    leader_id: Mapped[UUID | None] = employee("Leader", PICKED | WRITTEN)
    hr_officer_id: Mapped[UUID | None] = employee("HR officer", PAGE | WRITTEN)
    appraisal_id: Mapped[UUID | None] = link(
        "appraisal", "Appraisal", uses=PAGE | Use.CREATE
    )
    from_day: Mapped[date] = day("From", uses=PICKED | WRITTEN)
    until_day: Mapped[date] = day("Until", uses=PICKED | WRITTEN)
    concern: Mapped[str] = text("Why", uses=Use.PAGE | WRITTEN)
    cause: Mapped[str] = choice("Cause", Cause, uses=PICKED | WRITTEN)
    health_related: Mapped[bool] = restricted(
        flag("Health is a cause", False, uses=Use.PAGE | WRITTEN), HEALTH
    )
    help_given: Mapped[str | None] = text("Help given", uses=Use.PAGE | WRITTEN)
    longer_until: Mapped[date | None] = day("Longer until", uses=Use.PAGE)
    longer_why: Mapped[str | None] = text("Why longer", uses=Use.PAGE)
    result_note: Mapped[str | None] = text("Result", uses=Use.PAGE | WRITTEN)
    result_on: Mapped[date | None] = day("Result on", uses=Use.PAGE)
    status: Mapped[str] = choice("Status", PlanStatus, uses=PICKED)


def _plan_line(
    code: str, name: str, parent: str, title: str, shown: tuple, ends: Any = ""
) -> Any:
    return kind(
        code,
        name,
        read=f"performance.{code}.read",
        change=PLAN_CHANGE,
        lifecycle=none("a line of its record"),
        sees=THROUGH_PARENT,
        parent=parent,
        line="line",
        numbered=True,
        title=title,
        shown=(shown_to("staff", fields=shown),),
        ends=ends,
    )


class ImprovementItem(Record):
    __tablename__ = "improvement_items"
    __table_args__ = (
        sa.UniqueConstraint(
            "tenant_id", "plan_id", "line", name="uq_improvement_items_line"
        ),
        {"schema": SCHEMA},
    )
    __kind__ = _plan_line(
        "improvement_item",
        "What must improve",
        "plan_id",
        "what",
        ("plan_id", "line", "what", "measure", "by_day"),
        ends=removed_only("when its plan is still a draft"),
    )

    plan_id: Mapped[UUID] = link("improvement_plan", "Plan", uses=PAGE | Use.CREATE)
    line: Mapped[int] = whole("Line", uses=PAGE)
    what: Mapped[str] = text("What must improve", 500, uses=PAGE | WRITTEN)
    measure: Mapped[str | None] = text("How it is seen", 500, uses=PAGE | WRITTEN)
    by_day: Mapped[date | None] = day("By", uses=PAGE | WRITTEN)


class ImprovementReview(Record):
    __tablename__ = "improvement_reviews"
    __table_args__ = (
        sa.UniqueConstraint(
            "tenant_id", "plan_id", "line", name="uq_improvement_reviews_line"
        ),
        {"schema": SCHEMA},
    )
    __kind__ = _plan_line(
        "improvement_review",
        "Moment of review",
        "plan_id",
        "held_on",
        ("plan_id", "line", "held_on", "said"),
        ends=removed_only("when its plan is changed, while reviews may be"),
    )

    plan_id: Mapped[UUID] = link("improvement_plan", "Plan", uses=PAGE | Use.CREATE)
    line: Mapped[int] = whole("Line", uses=PAGE)
    held_on: Mapped[date] = day("On", uses=PAGE | WRITTEN)
    said: Mapped[str] = text("What was said", uses=PAGE | WRITTEN)


def _no_items(locked: Any, plan: ImprovementPlan) -> str | None:
    db = sa.orm.object_session(plan)
    assert db is not None
    if db.scalar(
        sa.select(ImprovementItem.id)
        .where(
            ImprovementItem.tenant_id == plan.tenant_id,
            ImprovementItem.plan_id == plan.id,
        )
        .limit(1)
    ):
        return None
    return "Say first what must improve."


def _longer(locked: Any, plan: ImprovementPlan, value: Act, now: datetime) -> list[Any]:
    until = date.fromisoformat(str(value.values["new_end"]))
    if until <= plan.until_day:
        raise ConflictError("The new last day is later.", code="blocked")
    plan.longer_until, plan.longer_why = until, value.reason
    return []


def _result(locked: Any, plan: ImprovementPlan, value: Act, now: datetime) -> list[Any]:
    plan.result_on = company_day(sa.orm.object_session(plan), plan.tenant_id, now)
    return []


PLAN_STEPS: dict[str, Step] = {
    "activate": Step(blocked=_no_items),
    "longer": Step(rule=_longer),
    "improve": Step(rule=_result),
    "escalate": Step(rule=_result),
}


def _for_another(ctx: ListContext, employee_id: UUID) -> None:
    if is_me(ctx, employee_id):
        raise ConflictError("Somebody else writes this for you.", code="blocked")
    may_for(ctx, employee_id)


def make_plan(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    given = dict(values)
    who = UUID(str(given["employee_id"]))
    _for_another(ctx, who)
    # here, not at the top: appraisals write plans
    from dotmac_performance.appraisals import Appraisal

    if given.get("appraisal_id"):
        source = ctx.db.get(Appraisal, UUID(str(given["appraisal_id"])))
        if source is None or source.employee_id != who:
            raise ConflictError("The appraisal is of somebody else.", code="blocked")
    given.setdefault("leader_id", asked_leader(ctx.db, ctx.tenant_id, who))
    ctx.db.add(
        ImprovementPlan(
            id=record_id,
            tenant_id=ctx.tenant_id,
            status=PlanStatus.DRAFT.value,
            **given,
        )
    )
    ctx.db.flush()
    return record_id


def unsettled_plan(db: Session, tenant_id: UUID, appraisal_id: UUID) -> bool:
    return bool(
        db.scalar(
            sa.select(ImprovementPlan.id)
            .where(
                ImprovementPlan.tenant_id == tenant_id,
                ImprovementPlan.appraisal_id == appraisal_id,
                ImprovementPlan.status.in_(UNSETTLED),
            )
            .limit(1)
        )
    )


def draft_plan(db: Session, appraisal: Any, today: date) -> None:
    """A draft for the leader where the review is under the limit; never active
    by itself, and only where the company switched it on."""
    tenant_id = appraisal.tenant_id
    if not resolve(db, LOW_SCORE_PLAN, tenant_id=tenant_id):
        return
    limit = Decimal(resolve(db, LOW_SCORE_PERCENT, tenant_id=tenant_id))
    if appraisal.manager_score * 100 >= limit * appraisal.highest:
        return
    if db.scalar(
        sa.select(ImprovementPlan.id)
        .where(
            ImprovementPlan.tenant_id == tenant_id,
            ImprovementPlan.appraisal_id == appraisal.id,
        )
        .limit(1)
    ):
        return
    new = uuid4()
    db.add(
        ImprovementPlan(
            id=new,
            tenant_id=tenant_id,
            employee_id=appraisal.employee_id,
            leader_id=appraisal.reviewer_id,
            appraisal_id=appraisal.id,
            from_day=today,
            until_day=today,
            concern=f"Result {appraisal.manager_score:f} of {appraisal.highest} "
            f"in {appraisal.round_name}",
            cause=Cause.OTHER.value,
            status=PlanStatus.DRAFT.value,
        )
    )


# ── Scorecard ───────────────────────────────────────────────────────────────


class Scorecard(Record):
    __tablename__ = "scorecards"
    __table_args__ = (
        sa.CheckConstraint("until_day >= from_day", name="ck_scorecards_period"),
        sa.Index("ix_scorecards_employee", "tenant_id", "employee_id", "until_day"),
        {"schema": SCHEMA},
    )
    __kind__ = kind(
        "scorecard",
        "Scorecard",
        read=CARD_READ,
        change=CARD_CHANGE,
        title="period_name",
        lifecycle=steps(
            "status",
            start="draft",
            actions=(
                action(
                    "finalise",
                    "Make final",
                    right=CARD_CHANGE,
                    from_states=("draft",),
                    to="final",
                    warns="A final scorecard is locked.",
                    undone_by="reopen",
                ),
                action(
                    "reopen",
                    "Reopen",
                    right=CARD_CHANGE,
                    from_states=("final",),
                    to="draft",
                    reason=True,
                    undone_by="finalise",
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        shown=(
            shown_to(
                "staff",
                account="employee_id",
                fields=(
                    "period_name",
                    "from_day",
                    "until_day",
                    "summary",
                    "total",
                    "change",
                    "status",
                ),
                only={"status": ("final",)},
                named="My scorecards",
            ),
        ),
        from_file="A draft only: nothing is submitted or decided by it.",
        ends=kept("The figures of a period; a wrong one is reopened."),
    )

    employee_id: Mapped[UUID] = employee("Staff member", PICKED | Use.CREATE)
    from_day: Mapped[date] = day("From", uses=PICKED | WRITTEN)
    until_day: Mapped[date] = day("Until", uses=PICKED | WRITTEN)
    period_name: Mapped[str] = text("Name of the period", 120, uses=PICKED | WRITTEN)
    summary: Mapped[str | None] = text("Summary", uses=Use.PAGE | WRITTEN)
    total: Mapped[Decimal | None] = quantity("Total", uses=PICKED)
    change: Mapped[Decimal | None] = quantity(
        "Change since the last one", minimum=None, uses=PICKED
    )
    working: Mapped[str | None] = text("How the total is made", uses=Use.PAGE)
    status: Mapped[str] = choice("Status", CardStatus, uses=PICKED)


class ScorecardRow(Record):
    __tablename__ = "scorecard_rows"
    __table_args__ = (
        sa.UniqueConstraint(
            "tenant_id", "scorecard_id", "line", name="uq_scorecard_rows_line"
        ),
        {"schema": SCHEMA},
    )
    __kind__ = kind(
        "scorecard_row",
        "Scorecard row",
        read="performance.scorecard_row.read",
        change=CARD_CHANGE,
        lifecycle=none("its scorecard's"),
        sees=THROUGH_PARENT,
        parent="scorecard_id",
        line="line",
        numbered=True,
        title="measure",
        shown=(
            shown_to(
                "staff",
                fields=(
                    "scorecard_id",
                    "line",
                    "view",
                    "measure",
                    "target",
                    "result",
                    "unit",
                    "weight",
                    "score",
                ),
            ),
        ),
        ends=removed_only("when its scorecard is still a draft"),
    )

    scorecard_id: Mapped[UUID] = link("scorecard", "Scorecard", uses=PAGE | Use.CREATE)
    line: Mapped[int] = whole("Line", uses=PAGE)
    view: Mapped[str] = choice("View", View, uses=PICKED | WRITTEN)
    measure: Mapped[str] = text("Measure", 200, uses=PAGE | WRITTEN)
    target: Mapped[Decimal] = quantity("Target", minimum=None, uses=PAGE | WRITTEN)
    result: Mapped[Decimal | None] = quantity(
        "Result", minimum=None, uses=PAGE | WRITTEN
    )
    unit: Mapped[str | None] = text("Unit", 40, uses=PAGE | WRITTEN)
    weight: Mapped[Decimal] = quantity("Weight", uses=PAGE | WRITTEN)
    score: Mapped[Decimal | None] = quantity(
        "Score in percent (empty: from the result)", uses=PAGE | WRITTEN
    )


def _rows(db: Session, card: Scorecard) -> list[ScorecardRow]:
    return list(
        db.scalars(
            sa.select(ScorecardRow)
            .where(
                ScorecardRow.tenant_id == card.tenant_id,
                ScorecardRow.scorecard_id == card.id,
            )
            .order_by(ScorecardRow.line)
        )
    )


def _not_complete(locked: Any, card: Scorecard) -> str | None:
    db = sa.orm.object_session(card)
    assert db is not None
    rows = _rows(db, card)
    if not rows or any(row.score is None and row.result is None for row in rows):
        return "Every row needs a result or a score."
    if sum(row.weight for row in rows) != 100:
        return "The weights don't make 100."
    return None


def _finalise(locked: Any, card: Scorecard, value: Act, now: datetime) -> list[Any]:
    db = sa.orm.object_session(card)
    assert db is not None
    made = Decimal(0)
    parts = []
    for row in _rows(db, card):
        if row.score is None:
            row.score = percent_of_target(row.result, row.target)
        made += row.weight * row.score
        parts.append(f"{row.weight:f}% x {row.score:f}")
    card.total = (made / 100).quantize(Decimal("0.01"), ROUND_HALF_UP)
    card.working = " + ".join(parts)
    before = db.scalar(
        sa.select(Scorecard.total)
        .where(
            Scorecard.tenant_id == card.tenant_id,
            Scorecard.employee_id == card.employee_id,
            Scorecard.status == CardStatus.FINAL.value,
            Scorecard.until_day < card.until_day,
        )
        .order_by(Scorecard.until_day.desc())
        .limit(1)
    )
    card.change = None if before is None else card.total - before
    return []


def _already_used(locked: Any, card: Scorecard) -> str | None:
    """A later final card has counted its change from this one."""
    db = sa.orm.object_session(card)
    assert db is not None
    later = db.scalar(
        sa.select(Scorecard.id)
        .where(
            Scorecard.tenant_id == card.tenant_id,
            Scorecard.employee_id == card.employee_id,
            Scorecard.status == CardStatus.FINAL.value,
            Scorecard.until_day > card.until_day,
        )
        .limit(1)
    )
    return None if later is None else "A later scorecard has used it."


def _unfinalise(locked: Any, card: Scorecard, value: Act, now: datetime) -> list[Any]:
    card.total = card.working = card.change = None
    return []


CARD_STEPS: dict[str, Step] = {
    "finalise": Step(blocked=_not_complete, rule=_finalise),
    "reopen": Step(blocked=_already_used, rule=_unfinalise),
}


def make_card(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    _for_another(ctx, UUID(str(values["employee_id"])))
    ctx.db.add(
        Scorecard(
            id=record_id,
            tenant_id=ctx.tenant_id,
            status=CardStatus.DRAFT.value,
            **values,
        )
    )
    ctx.db.flush()
    return record_id


__all__ = [
    "CARD_STEPS",
    "PLAN_STEPS",
    "ImprovementItem",
    "ImprovementPlan",
    "ImprovementReview",
    "Scorecard",
    "ScorecardRow",
    "draft_plan",
    "make_card",
    "make_plan",
    "unsettled_plan",
]
