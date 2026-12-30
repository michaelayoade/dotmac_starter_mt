"""Appraisal rounds: who is judged, over which period, by when. Opening a round
makes the appraisals; the list of who is chosen is shown first."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

import sqlalchemy as sa
from dotmac_kernel.action_preview import Worked
from dotmac_kernel.audit_record import acting
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Record,
    action,
    choice,
    day,
    flag,
    kept,
    kind,
    lets_go,
    link,
    steps,
    text,
    whole,
)
from dotmac_kernel.lists import ListContext
from dotmac_kernel.record_actions import Act, Step
from dotmac_kernel.settings_resolver import resolve
from dotmac_people import (
    EmployeeStatus,
    staff_seen,
)
from sqlalchemy.orm import Mapped, Session

from dotmac_performance.appraisals import Appraisal, AppraisalArea
from dotmac_performance.lists import (
    FOUND,
    PAGE,
    PICKED,
    SCHEMA,
    WRITTEN,
    AppraisalTemplate,
    ResultArea,
    TemplateArea,
    department,
    job_title,
    templates_for,
)
from dotmac_performance.notices import MANAGER_DUE, OPENED, SELF_DUE, tell
from dotmac_performance.settings import (
    FINAL_DAYS,
    HIGHEST_SCORE,
    MANAGER_DAYS,
    REMINDER_DAYS,
    SELF_DAYS,
)
from dotmac_performance.team import asked_leader

READ = "performance.appraisal_round.read"
CHANGE = "performance.appraisal_round.change"


class RoundStatus(StrEnum):
    DRAFT = "draft"
    OPEN = "open"
    REVIEW = "review"
    CALIBRATION = "calibration"
    DONE = "done"
    CANCELLED = "cancelled"


def _people(db: Session, round_: Any) -> list[tuple[Any, Any]]:
    """Whom the round judges, each with the template that fits (or ``None``)."""
    seen = staff_seen(round_.tenant_id).subquery()
    query = sa.select(seen).where(
        # on purpose the status: nobody is reviewed while leaving (D-1725)
        seen.c.status == EmployeeStatus.ACTIVE,
        seen.c.id.not_in(
            sa.select(Appraisal.employee_id).where(
                Appraisal.tenant_id == round_.tenant_id,
                Appraisal.round_id == round_.id,
            )
        ),
    )
    if round_.department_id:
        query = query.where(seen.c.department_id == round_.department_id)
    if round_.job_title_id:
        query = query.where(seen.c.job_title_id == round_.job_title_id)
    if round_.months_of_service:
        latest = _months_before(round_.judged_until, round_.months_of_service)
        query = query.where(seen.c.joined <= latest)
    if not round_.with_probation:
        query = query.where(
            sa.or_(
                seen.c.confirmed_on.is_not(None),
                seen.c.probation_until.is_(None),
                seen.c.probation_until < round_.runs_from,
            )
        )
    fixed = (
        db.get(AppraisalTemplate, round_.template_id) if round_.template_id else None
    )
    found = []
    for person in db.execute(query.order_by(seen.c.name, seen.c.id)):
        template = fixed or templates_for(
            db, round_.tenant_id, person.job_title_id, person.department_id
        )
        found.append((person, template))
    return found


def _months_before(day_: date, months: int) -> date:
    year, month = divmod(day_.year * 12 + day_.month - 1 - months, 12)
    return date(year, month + 1, min(day_.day, 28))


def _preview(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> Worked:
    round_ = ctx.db.get(AppraisalRound, UUID(str(record_id)))
    assert round_ is not None
    rows = []
    made = 0
    for person, template in _people(ctx.db, round_):
        if template is None:
            said = "left out: no template fits"
        else:
            above = asked_leader(ctx.db, ctx.tenant_id, person.id)
            seen = staff_seen(ctx.tenant_id).subquery()
            leader = ctx.db.execute(
                sa.select(seen.c.name).where(seen.c.id == above)
            ).first()
            said = leader.name if leader else "no leader"
            made += 1
        rows.append((str(person.name or ""), str(said)))
    return Worked(
        columns=("Staff member", "Reviewer"),
        rows=tuple(rows),
        totals=(("Appraisals to make", Decimal(made)),),
    )


class AppraisalRound(Record):
    __tablename__ = "appraisal_rounds"
    __table_args__ = (
        sa.UniqueConstraint("tenant_id", "code", name="uq_appraisal_rounds_code"),
        sa.CheckConstraint(
            "runs_until >= runs_from AND judged_until >= judged_from",
            name="ck_appraisal_rounds_period",
        ),
        {"schema": SCHEMA},
    )
    __kind__ = kind(
        "appraisal_round",
        "Appraisal round",
        read=READ,
        change=CHANGE,
        lifecycle=steps(
            "status",
            start="draft",
            open={
                "self_due": ("open",),
                "manager_due": ("open", "review"),
                "final_due": ("open", "review", "calibration"),
            },
            actions=(
                action(
                    "open",
                    "Open",
                    right=CHANGE,
                    from_states=("draft",),
                    to="open",
                    works_out=_preview,
                    undone_by="cancel",
                ),
                action(
                    "review",
                    "Start the reviews",
                    right=CHANGE,
                    from_states=("open",),
                    to="review",
                    undone_by="can't be undone, because a round only moves forward",
                ),
                action(
                    "calibrate",
                    "Compare the results",
                    right=CHANGE,
                    from_states=("review",),
                    to="calibration",
                    undone_by="can't be undone, because a round only moves forward",
                ),
                action(
                    "finish",
                    "Finish",
                    right=CHANGE,
                    from_states=("review", "calibration"),
                    to="done",
                    undone_by=(
                        "can't be undone, because a finished round is kept; a "
                        "new one is opened instead"
                    ),
                ),
                lets_go(
                    action(
                        "cancel",
                        "Cancel",
                        right=CHANGE,
                        from_states=("draft", "open", "review", "calibration"),
                        to="cancelled",
                        reason=True,
                        undone_by="can't be undone, because a new round is made instead",
                    )
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        ends=kept("A round is finished or cancelled; it stays."),
    )

    code: Mapped[str] = text("Code", 40, uses=FOUND | Use.CREATE)
    name: Mapped[str] = text("Name", 160, uses=FOUND | WRITTEN)
    description: Mapped[str | None] = text("Description", uses=Use.PAGE | WRITTEN)
    judged_from: Mapped[date] = day("Judged from", uses=PAGE | WRITTEN)
    judged_until: Mapped[date] = day("Judged until", uses=PAGE | WRITTEN)
    runs_from: Mapped[date] = day("Runs from", uses=PICKED | WRITTEN)
    runs_until: Mapped[date] = day("Runs until", uses=PICKED | WRITTEN)
    self_due: Mapped[date | None] = day("Last day for self", uses=PAGE | WRITTEN)
    manager_due: Mapped[date | None] = day(
        "Last day for the leader", uses=PAGE | WRITTEN
    )
    final_due: Mapped[date | None] = day(
        "Last day for the final talk", uses=PAGE | WRITTEN
    )
    with_probation: Mapped[bool] = flag(
        "With people in probation", False, uses=PAGE | WRITTEN
    )
    months_of_service: Mapped[int | None] = whole(
        "Months of service", minimum=0, uses=PAGE | WRITTEN
    )
    year: Mapped[int | None] = whole("Year", uses=PICKED | WRITTEN)
    quarter: Mapped[int | None] = whole("Quarter", minimum=1, uses=PICKED | WRITTEN)
    earlier_round_id: Mapped[UUID | None] = link(
        "appraisal_round", "Earlier round", uses=PAGE | WRITTEN
    )
    template_id: Mapped[UUID | None] = link(
        "appraisal_template",
        "Template (empty: by job title and department)",
        uses=PAGE | WRITTEN,
    )
    department_id: Mapped[UUID | None] = department("Only this department")
    job_title_id: Mapped[UUID | None] = job_title("Only this job title")
    status: Mapped[str] = choice("Status", RoundStatus, uses=PICKED)


def _open(locked: Any, round_: AppraisalRound, value: Act, now: datetime) -> list[Any]:
    db = sa.orm.object_session(round_)
    assert db is not None
    tenant_id = round_.tenant_id

    def after(start: date, setting: Any) -> date:
        return start + timedelta(days=resolve(db, setting, tenant_id=tenant_id))

    if round_.self_due is None:
        round_.self_due = after(round_.runs_from, SELF_DAYS)
    if round_.manager_due is None:
        round_.manager_due = after(round_.self_due, MANAGER_DAYS)
    if round_.final_due is None:
        round_.final_due = after(round_.manager_due, FINAL_DAYS)
    usual = resolve(db, HIGHEST_SCORE, tenant_id=tenant_id)
    for person, template in _people(db, round_):
        if template is None:
            continue
        appraisal = Appraisal(
            id=uuid4(),
            tenant_id=tenant_id,
            employee_id=person.id,
            employee_name=person.name or "",
            department_id=person.department_id,
            round_id=round_.id,
            round_name=round_.name,
            template_id=template.id,
            reviewer_id=asked_leader(db, tenant_id, person.id),
            highest=template.highest_score or usual,
            status="self_assessment",
        )
        db.add(appraisal)
        db.flush()
        areas = db.execute(
            sa.select(TemplateArea, ResultArea.name)
            .join(ResultArea, ResultArea.id == TemplateArea.result_area_id)
            .where(
                TemplateArea.tenant_id == tenant_id,
                TemplateArea.template_id == template.id,
            )
            .order_by(TemplateArea.line)
        )
        for line, (area, name) in enumerate(areas, 1):
            db.add(
                AppraisalArea(
                    tenant_id=tenant_id,
                    appraisal_id=appraisal.id,
                    line=line,
                    result_area_id=area.result_area_id,
                    area_name=name,
                    weight=area.weight,
                )
            )
        tell(
            db,
            tenant_id,
            OPENED,
            person.id,
            str(appraisal.id),
            round=round_.name,
            due=round_.self_due,
        )
    db.flush()
    return []


def remind(db: Session, tenant_id: UUID, today: date) -> int:
    """Tell who is due, once, and go on without a self-assessment whose day has
    passed once the reviews have started."""
    early = timedelta(days=resolve(db, REMINDER_DAYS, tenant_id=tenant_id))
    rows = db.execute(
        sa.select(Appraisal, AppraisalRound)
        .join(AppraisalRound, AppraisalRound.id == Appraisal.round_id)
        .where(
            Appraisal.tenant_id == tenant_id,
            Appraisal.status.in_(("self_assessment", "manager_review")),
            AppraisalRound.status.in_(("open", "review", "calibration")),
        )
        .order_by(Appraisal.id)
        .with_for_update(of=Appraisal, skip_locked=True)
    ).all()
    done = 0
    for appraisal, round_ in rows:
        own = appraisal.status == "self_assessment"
        due = round_.self_due if own else round_.manager_due
        if due is None:
            continue
        if own and round_.status != "open" and today > due:
            # here, not at the top: the manifest stands on this file
            from dotmac_performance.manifest import module

            with acting(db, module, Appraisal, "skip_self", cause="round_review"):
                appraisal.status = "manager_review"
            done += 1
        elif due - early <= today <= due:
            tell(
                db,
                tenant_id,
                SELF_DUE if own else MANAGER_DUE,
                appraisal.employee_id if own else appraisal.reviewer_id,
                f"{appraisal.id}:{due}",
                round=appraisal.round_name,
                name=appraisal.employee_name,
                due=due,
            )
            done += 1
    return done


ROUND_STEPS: dict[str, Step] = {
    # the areas are lines of the appraisals made here
    "open": Step(writes=(Appraisal,), rule=_open),
}

__all__ = ["ROUND_STEPS", "AppraisalRound", "remind"]
