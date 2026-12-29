"""Goals, the one goal record of the platform, with their measured values.

A measured value is never changed: a new row corrects it, and the database gives
the program no way to change one but its approval. The status in the middle
(on track, at risk, achieved) follows the newest value; every other status is a
person's step.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

import sqlalchemy as sa
from dotmac_kernel.audit_columns import audited
from dotmac_kernel.audit_record import acting
from dotmac_kernel.datasets import Use
from dotmac_kernel.display import company_day
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    STAFF,
    THROUGH_PARENT,
    Record,
    action,
    choice,
    day,
    existing,
    flag,
    kept,
    kind,
    lets_go,
    link,
    none,
    percentage,
    quantity,
    shown_to,
    steps,
    text,
)
from dotmac_kernel.exceptions import BadRequestError, ConflictError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Base, Party, Tenant, TimestampMixin
from dotmac_kernel.party_held import ignored, says
from dotmac_kernel.record_actions import Act, Step
from dotmac_kernel.record_kind import action as other_action
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy.orm import Mapped, Session, mapped_column, object_session

from dotmac_performance.asks import ask, staff, words
from dotmac_performance.lists import (
    FOUND,
    PAGE,
    PICKED,
    SCHEMA,
    WRITTEN,
    GoalTemplate,
    employee,
    person,
)
from dotmac_performance.measured import (
    comes_by_itself,
    may_follow,
    person_may_follow,
)
from dotmac_performance.settings import AMBER_AT, GREEN_AT
from dotmac_performance.team import is_me, may_for

READ = "performance.goal.read"
CHANGE = "performance.goal.change"
#: Record what a goal reached.
RECORD = "performance.goal.record"
#: Say a measured value is right.
APPROVE = "performance.goal.approve"

#: The statuses in which values are recorded.
MEASURING = ("active", "on_track", "at_risk", "achieved")
RUNNING = ("draft", *MEASURING)
#: Held by nobody: these steps are taken when a value is measured.
FOLLOW = "performance.goal.follow"
_FOLLOWS = (
    ("achieve", "Achieved", "achieved"),
    ("keep_on_track", "On track", "on_track"),
    ("flag_at_risk", "At risk", "at_risk"),
)


class GoalStatus(StrEnum):
    DRAFT = "draft"
    ACTIVE = "active"
    ON_TRACK = "on_track"
    AT_RISK = "at_risk"
    ACHIEVED = "achieved"
    COMPLETED = "completed"
    MISSED = "missed"
    MOVED = "moved"
    CANCELLED = "cancelled"


class Noted(StrEnum):
    BY_HAND = "by_hand"
    SYSTEM = "system"


def _step(code: str, label: str, start: Any, to: str, **more: Any) -> Any:
    return action(code, label, right=CHANGE, from_states=start, to=to, **more)


class Goal(Record):
    __tablename__ = "goals"
    __table_args__ = (
        sa.CheckConstraint("until_day >= from_day", name="ck_goals_period"),
        sa.Index("ix_goals_employee", "tenant_id", "employee_id", "until_day"),
        {"schema": SCHEMA},
    )
    __kind__ = kind(
        "goal",
        "Goal",
        read=READ,
        change=CHANGE,
        lifecycle=steps(
            "status",
            start="draft",
            running=RUNNING,
            open={"notes": MEASURING},
            actions=(
                _step(
                    "start",
                    "Start",
                    ("draft",),
                    "active",
                    undone_by="cancel",
                ),
                # taken by `add_value` alone, when the newest value says so
                *(
                    action(
                        code,
                        label,
                        right=FOLLOW,
                        from_states=MEASURING,
                        to=to,
                        follows=("measured",),
                        undone_by="keep_on_track"
                        if code != "keep_on_track"
                        else "achieve",
                    )
                    for code, label, to in _FOLLOWS
                ),
                _step(
                    "complete",
                    "Complete",
                    MEASURING,
                    "completed",
                    undone_by=(
                        "can't be undone, because a completed goal stays; a "
                        "new one is set instead"
                    ),
                ),
                lets_go(
                    _step(
                        "miss",
                        "Missed",
                        MEASURING,
                        "missed",
                        reason=True,
                        undone_by="reopen",
                    )
                ),
                _step(
                    "reopen",
                    "Reopen",
                    ("missed",),
                    "active",
                    reason=True,
                    undone_by="miss",
                ),
                action(
                    "move",
                    "Move to another period",
                    right=CHANGE,
                    from_states=MEASURING,
                    to="moved",
                    ask={"new_from": day("From"), "new_until": day("Until")},
                    undone_by=(
                        "can't be undone, because the goal goes on as the new "
                        "one it was moved to"
                    ),
                ),
                lets_go(
                    _step(
                        "cancel",
                        "Cancel",
                        RUNNING,
                        "cancelled",
                        reason=True,
                        undone_by="can't be undone, because a new goal is set instead",
                    )
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        shown=(
            shown_to(
                STAFF,
                account="employee_id",
                fields=(
                    "name",
                    "description",
                    "from_day",
                    "until_day",
                    "target",
                    "unit",
                    "weight",
                    "lower_is_better",
                    "achieved",
                    "score",
                    "status",
                    "proposed_by_self",
                ),
                # a proposal: somebody else starts it
                creates=(
                    "name",
                    "description",
                    "from_day",
                    "until_day",
                    "target",
                    "unit",
                    "lower_is_better",
                ),
                named="My goals",
            ),
        ),
        ends=kept("A goal is completed, missed or cancelled; it stays."),
    )

    employee_id: Mapped[UUID] = employee("Staff member", PICKED | Use.CREATE)
    name: Mapped[str] = text("Goal", 200, uses=FOUND | WRITTEN)
    description: Mapped[str | None] = text("Description", uses=Use.PAGE | WRITTEN)
    result_area_id: Mapped[UUID | None] = link(
        "result_area", "Result area", uses=PICKED | WRITTEN
    )
    from_day: Mapped[date] = day("From", uses=PICKED | WRITTEN)
    until_day: Mapped[date] = day("Until", uses=PICKED | WRITTEN)
    target: Mapped[Decimal] = quantity("Target", minimum=None, uses=PAGE | WRITTEN)
    lowest: Mapped[Decimal | None] = quantity(
        "Value worth nothing", minimum=None, uses=Use.PAGE | WRITTEN
    )
    best: Mapped[Decimal | None] = quantity(
        "Value beyond which no more counts", minimum=None, uses=Use.PAGE | WRITTEN
    )
    unit: Mapped[str | None] = text("Unit", 40, uses=PAGE | WRITTEN)
    lower_is_better: Mapped[bool] = flag(
        "Lower is better", False, uses=Use.PAGE | WRITTEN
    )
    weight: Mapped[Decimal | None] = percentage("Weight", uses=PAGE | WRITTEN)
    green_at: Mapped[Decimal | None] = percentage(
        "Achieved at percent", maximum=None, uses=Use.PAGE | WRITTEN
    )
    amber_at: Mapped[Decimal | None] = percentage(
        "On track from percent", maximum=None, uses=Use.PAGE | WRITTEN
    )
    notes: Mapped[str | None] = text("Notes", uses=Use.PAGE | WRITTEN)
    #: A measure of another module; chosen when the goal is made.
    measure_code: Mapped[str | None] = text("Comes by itself from", 120, uses=Use.PAGE)
    proposed_by_self: Mapped[bool] = flag("Proposed by the person", False, uses=PAGE)
    achieved: Mapped[Decimal | None] = quantity("Reached", minimum=None, uses=PAGE)
    score: Mapped[Decimal | None] = percentage(
        "Percent of target", maximum=None, uses=PICKED
    )
    status: Mapped[str] = choice("Status", GoalStatus, uses=PICKED)


@audited()
class GoalMeasure(Base, TimestampMixin):
    """One measured value. Added, never changed; only its approval is noted."""

    __tablename__ = "goal_measures"
    __table_args__ = (
        sa.UniqueConstraint("tenant_id", "id", name="uq_goal_measures_tenant_id_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "goal_id"],
            [f"{SCHEMA}.goals.tenant_id", f"{SCHEMA}.goals.id"],
            name="fk_goal_measures_goal_id",
            ondelete="RESTRICT",
        ),
        *(
            sa.ForeignKeyConstraint(
                ["tenant_id", who],
                [Party.__table__.c.tenant_id, Party.__table__.c.id],
                name=f"fk_goal_measures_{who}",
                ondelete="RESTRICT",
            )
            for who in ("by_id", "approved_by_id")
        ),
        sa.Index("ix_goal_measures_goal_id", "tenant_id", "goal_id"),
        {"schema": SCHEMA},
    )

    id: Mapped[UUID] = mapped_column(sa.Uuid(), primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(
        sa.Uuid(),
        sa.ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"),
        nullable=False,
    )
    goal_id: Mapped[UUID] = mapped_column(sa.Uuid(), nullable=False)
    value_date: Mapped[date] = mapped_column(sa.Date(), nullable=False)
    value: Mapped[Decimal] = mapped_column(sa.Numeric(20, 6), nullable=False)
    score: Mapped[Decimal] = mapped_column(sa.Numeric(9, 4), nullable=False)
    proof: Mapped[str | None] = mapped_column(sa.String(500))
    how: Mapped[str] = mapped_column(sa.String(8), nullable=False)
    by_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    approved_by_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    approved_on: Mapped[date | None] = mapped_column(sa.Date())


existing(
    GoalMeasure,
    kind(
        "goal_measure",
        "Measured value",
        read="performance.goal_measure.read",
        change="performance.goal_measure.change",
        lifecycle=none("added to, never changed"),
        sees=THROUGH_PARENT,
        parent="goal_id",
        ends=kept("A measured value is part of the goal's record."),
        title="value_date",
        plural="Measured values",
        shown=(
            shown_to(
                STAFF,
                fields=(
                    "goal_id",
                    "value_date",
                    "value",
                    "score",
                    "proof",
                    "how",
                    "approved_on",
                ),
            ),
        ),
    ),
    forms=False,
    goal_id=link("goal", "Goal", uses=PAGE),
    value_date=day("Date", uses=PAGE),
    value=quantity("Value", minimum=None, uses=PAGE),
    score=percentage("Percent of target", maximum=None, uses=PAGE),
    proof=text("Proof", 500, uses=PAGE),
    how=text("Entered", 8, uses=PAGE),
    by_id=person("By"),
    approved_by_id=person("Approved by"),
    approved_on=day("Approved on", uses=PAGE),
)


def _worst(target: Decimal, lowest: Decimal | None, down: bool) -> Decimal:
    if lowest is not None:
        return lowest
    return 2 * target if down else Decimal(0)


def percent_of_target(
    value: Decimal,
    target: Decimal,
    lowest: Decimal | None = None,
    best: Decimal | None = None,
    lower_is_better: bool = False,
) -> Decimal:
    """How much of the way from the value worth nothing to the target was made,
    in percent, never below 0 and never above what ``best`` allows (else 100).
    Without a lowest value nothing is worth nothing, and where lower is better
    twice the target is."""
    worst = _worst(target, lowest, lower_is_better)
    way = target - worst
    if not way:
        reached = value <= target if lower_is_better else value >= target
        return Decimal(100 if reached else 0)
    whole = Decimal(100)
    cap = whole if best is None else max((best - worst) / way * 100, whole)
    done = (value - worst) / way * 100
    return max(Decimal(0), min(done, cap, Decimal(10000))).quantize(Decimal("0.01"))


#: What says how a value is turned into percent.
_REACH = frozenset({"target", "lowest", "best", "lower_is_better"})


def check_goal(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """The value beyond which no more counts is not short of the target: the
    target alone is worth 100 percent."""
    held = ctx.db.get(Goal, record_id)
    if held is not None and not _REACH & set(values):
        return  # a started goal kept from before still takes its notes

    def said(name: str) -> Any:
        return values[name] if name in values else getattr(held, name, None)

    target, lowest, best = said("target"), said("lowest"), said("best")
    if target is None or best is None:
        return
    down = bool(said("lower_is_better"))
    worst = _worst(target, lowest, down)
    if worst != target:  # the way to the target says which side is better
        down = worst > target
    if best > target if down else best < target:
        raise BadRequestError(
            "The value beyond which no more counts lies before the target. "
            "Say the target or a better value, or leave it empty."
        )


def _follow(db: Session, goal: Goal, status: str) -> None:
    """The one place the middle status changes: by its declared step."""
    if goal.status == status:
        return
    # here, not at the top: the manifest stands on this file
    from dotmac_performance.manifest import module

    step = next(code for code, _, to in _FOLLOWS if to == status)
    with acting(db, module, Goal, step, cause="measured"):
        goal.status = status


def add_value(
    db: Session,
    goal: Goal,
    *,
    value: Decimal,
    on: date,
    how: Noted,
    by_id: UUID | None,
    proof: str | None = None,
) -> None:
    """A new measured row, and the goal's figure and status after it. The caller
    holds the goal locked."""
    score = percent_of_target(
        value, goal.target, goal.lowest, goal.best, goal.lower_is_better
    )
    later = db.scalar(
        sa.select(GoalMeasure.id)
        .where(
            GoalMeasure.tenant_id == goal.tenant_id,
            GoalMeasure.goal_id == goal.id,
            GoalMeasure.value_date > on,
        )
        .limit(1)
    )
    db.add(
        GoalMeasure(
            tenant_id=goal.tenant_id,
            goal_id=goal.id,
            value_date=on,
            value=value,
            score=score,
            proof=(proof or "").strip() or None,
            how=how.value,
            by_id=by_id,
        )
    )
    if later is not None:  # an older value doesn't move the goal back
        return
    goal.achieved, goal.score = value, score
    green = goal.green_at
    if green is None:
        green = Decimal(resolve(db, GREEN_AT, tenant_id=goal.tenant_id))
    amber = goal.amber_at
    if amber is None:
        amber = Decimal(resolve(db, AMBER_AT, tenant_id=goal.tenant_id))
    if score >= green:
        _follow(db, goal, "achieved")
    elif score >= amber:
        _follow(db, goal, "on_track")
    else:
        _follow(db, goal, "at_risk")
    db.flush()


def _not_by_hand(locked: Any, goal: Goal) -> str | None:
    return "This follows the measured value."


def _locked_goal(ctx: ListContext, record_id: UUID | str) -> Goal:
    goal = ctx.db.get(Goal, UUID(str(record_id)), with_for_update=True)
    if goal is None or goal.tenant_id != ctx.tenant_id:
        raise ConflictError("This record was not found.", code="blocked")
    return goal


def _record(ctx: ListContext, record_id: str, values: Any) -> None:
    goal = _locked_goal(ctx, record_id)
    _for_another(ctx, goal.employee_id)
    if goal.status not in MEASURING:
        raise ConflictError("Only a started goal takes values.", code="blocked")
    if goal.measure_code and comes_by_itself(goal.measure_code):
        raise ConflictError("This value comes by itself.", code="blocked")
    add_value(
        ctx.db,
        goal,
        value=Decimal(str(values["value"])),
        on=date.fromisoformat(str(values["value_date"])),
        how=Noted.BY_HAND,
        by_id=UUID(ctx.actor_id),
        proof=str(values.get("proof") or ""),
    )


RECORD_VALUE = other_action(
    "record_value",
    words("action.record_value", "Record a value"),
    RECORD,
    _record,
    ask=(
        ask("value_date", "Date", "date"),
        ask("value", "Value reached", "number", value_type="decimal", decimals=6),
        ask("proof", "Proof", required=False, max_length=500),
    ),
)


def _move(locked: Any, goal: Goal, value: Act, now: datetime) -> list[Any]:
    start, end = value.values["new_from"], value.values["new_until"]
    if end < start:
        raise ConflictError("The last day is before the first.", code="blocked")
    # the new goal takes the figure too: only for somebody who may read it
    if goal.measure_code and not person_may_follow(
        object_session(goal),
        locked.tenant_id,
        UUID(locked.actor_id),
        goal.measure_code,
    ):
        raise ConflictError(
            "This goal is filled from a figure you may not see.", code="blocked"
        )
    kept = (
        "tenant_id",
        "employee_id",
        "name",
        "description",
        "result_area_id",
        "target",
        "lowest",
        "best",
        "unit",
        "lower_is_better",
        "weight",
        "green_at",
        "amber_at",
        "notes",
        "measure_code",
    )
    return [
        Goal(
            id=uuid4(),
            from_day=start,
            until_day=end,
            status=GoalStatus.DRAFT,
            **{name: getattr(goal, name) for name in kept},
        )
    ]


def _counted(locked: Any, goal: Goal) -> str | None:
    """A missed goal stays missed once a completed appraisal has counted it."""
    from dotmac_performance.appraisals import counted_goal

    db = object_session(goal)
    assert db is not None
    if counted_goal(db, goal.tenant_id, goal.id):
        return "A completed appraisal has counted it."
    return None


GOAL_STEPS: dict[str, Step] = {
    "reopen": Step(blocked=_counted),
    **{code: Step(blocked=_not_by_hand) for code, _, _ in _FOLLOWS},
    "move": Step(rule=_move),
}


def _for_another(ctx: ListContext, employee_id: UUID) -> None:
    """Nobody writes their own goal's record: they propose it, somebody else
    starts and judges it."""
    if is_me(ctx, employee_id):
        raise ConflictError("Propose your own goal under My goals.", code="blocked")
    may_for(ctx, employee_id)


def propose_own(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    """The person's own proposal: a draft, shown as theirs."""
    ctx.db.add(
        Goal(
            id=record_id,
            tenant_id=ctx.tenant_id,
            status=GoalStatus.DRAFT.value,
            proposed_by_self=True,
            **values,
        )
    )
    ctx.db.flush()
    return record_id


def make_goal(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    given = dict(values)
    _for_another(ctx, UUID(str(given["employee_id"])))
    code = str(given.pop("measure", "") or "")
    if code:
        if not may_follow(ctx, code):
            raise ConflictError("There is no such measure here.", code="blocked")
        given["measure_code"] = code
    ctx.db.add(
        Goal(
            id=record_id,
            tenant_id=ctx.tenant_id,
            status=GoalStatus.DRAFT.value,
            **given,
        )
    )
    ctx.db.flush()
    return record_id


def from_template(ctx: ListContext, record_id: UUID | str, values: Any) -> None:
    """A draft goal for one person from a goal template."""
    template = ctx.db.get(GoalTemplate, UUID(str(record_id)))
    if template is None or template.tenant_id != ctx.tenant_id:
        raise ConflictError("This template was not found.", code="blocked")
    if not template.active:
        raise ConflictError("This template is not in use.", code="blocked")
    who = UUID(str(values["staff_member"]))
    _for_another(ctx, who)
    start = date.fromisoformat(str(values["start_day"]))
    end = date.fromisoformat(str(values["end_day"]))
    if end < start:
        raise ConflictError("The last day is before the first.", code="blocked")
    ctx.db.add(
        Goal(
            id=uuid4(),
            tenant_id=ctx.tenant_id,
            employee_id=who,
            name=template.name,
            result_area_id=template.result_area_id,
            from_day=start,
            until_day=end,
            target=template.target,
            unit=template.unit,
            weight=template.weight,
            lower_is_better=template.lower_is_better,
            green_at=template.green_at,
            amber_at=template.amber_at,
            status=GoalStatus.DRAFT,
        )
    )
    ctx.db.flush()


FROM_TEMPLATE = other_action(
    "give",
    words("action.give_goal", "Give to a staff member"),
    CHANGE,
    from_template,
    ask=(
        ask("staff_member", "Staff member", "select", options=staff),
        ask("start_day", "From", "date"),
        ask("end_day", "Until", "date"),
    ),
)


def _approve(ctx: ListContext, record_id: UUID | str, values: Any) -> None:
    row = ctx.db.get(GoalMeasure, UUID(str(record_id)))
    if row is None or row.tenant_id != ctx.tenant_id:
        raise ConflictError("This record was not found.", code="blocked")
    goal = ctx.db.get(Goal, row.goal_id, with_for_update=True)
    assert goal is not None
    may_for(ctx, goal.employee_id)
    if is_me(ctx, goal.employee_id):
        raise ConflictError("Somebody else approves your values.", code="blocked")
    if row.approved_by_id is not None:
        raise ConflictError("This is approved already.", code="blocked")
    row.approved_by_id = UUID(ctx.actor_id)
    row.approved_on = company_day(ctx.db, ctx.tenant_id, datetime.now(UTC))


APPROVE_VALUE = other_action(
    "approve",
    words("action.approve_value", "Approve"),
    APPROVE,
    _approve,
    confirm=words("action.approve_value.effect", "You say this value is right."),
)


__all__ = [
    "APPROVE_VALUE",
    "FROM_TEMPLATE",
    "GOAL_STEPS",
    "RECORD_VALUE",
    "Goal",
    "GoalMeasure",
    "add_value",
    "check_goal",
    "make_goal",
    "propose_own",
    "percent_of_target",
]


# what a merge and a retiring do with each column that may name a person
says(GoalMeasure.by_id, ignored("history, kept in the name it was made in"))
