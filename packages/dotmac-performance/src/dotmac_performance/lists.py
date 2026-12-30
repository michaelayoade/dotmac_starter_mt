"""The settings lists: result areas, goal templates and appraisal templates.

A template is used only while its weights make 100; a change takes it out of use
first. What was made from it keeps its own copy.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.datasets import Use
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
    link,
    link_outside,
    none,
    percentage,
    quantity,
    removed_only,
    steps,
    text,
    whole,
)
from dotmac_kernel.record_actions import Step
from dotmac_people import records as _people  # noqa: F401  (declares the kinds)
from sqlalchemy.orm import Mapped, Session

SCHEMA = "mod_perf"
#: The keys into the staff directory these tables hold.
DIRECTORY = "staff_directory_catalog.v1"
DEPARTMENTS = "staff_department_catalog.v1"
SETTINGS = "performance.settings.manage"

PAGE = Use.LIST | Use.PAGE
FOUND = PAGE | Use.SEARCH | Use.FILTER
PICKED = PAGE | Use.FILTER
WRITTEN = Use.CREATE | Use.CHANGE


class View(StrEnum):
    MONEY = "money"
    CUSTOMER = "customer"
    WORK = "work"
    LEARNING = "learning"


class Counted(StrEnum):
    AMOUNT = "amount"
    NUMBER = "number"
    PERCENT = "percent"
    YES_NO = "yes_no"


class Often(StrEnum):
    ONCE = "once"
    WEEKLY = "weekly"
    MONTHLY = "monthly"
    QUARTERLY = "quarterly"
    YEARLY = "yearly"


class TemplateStatus(StrEnum):
    DRAFT = "draft"
    ACTIVE = "active"


def department(label: str = "Department", uses: Use = PICKED | WRITTEN) -> Any:
    return link_outside(
        "people", "staff_department", label, prerequisite=DEPARTMENTS, uses=uses
    )


def job_title(label: str = "Job title", uses: Use = PICKED | WRITTEN) -> Any:
    return link_outside("people", "job_title", label, prerequisite=DIRECTORY, uses=uses)


def employee(label: str, uses: Use = PICKED | WRITTEN) -> Any:
    return link_outside("people", "employee", label, prerequisite=DIRECTORY, uses=uses)


def person(label: str, uses: Use = PAGE) -> Any:
    return link_outside(
        "kernel", "party", label, prerequisite="party_person_catalog.v1", uses=uses
    )


def list_kind(code: str, name: str, **more: Any) -> Any:
    return kind(
        code,
        name,
        read=f"performance.{code}.read",
        change=SETTINGS,
        lifecycle=more.pop("lifecycle", none("in use or not")),
        sees=EVERYONE_WITH_THE_RIGHT,
        **more,
    )


class ResultArea(Record):
    __tablename__ = "result_areas"
    __table_args__ = (
        sa.UniqueConstraint("tenant_id", "code", name="uq_result_areas_code"),
        {"schema": SCHEMA},
    )
    __kind__ = list_kind("result_area", "Result area", ends="active")

    code: Mapped[str] = text("Code", 40, uses=FOUND | Use.CREATE)
    name: Mapped[str] = text("Name", 160, uses=FOUND | WRITTEN)
    description: Mapped[str | None] = text("Description", uses=Use.PAGE | WRITTEN)
    department_id: Mapped[UUID | None] = department()
    job_title_id: Mapped[UUID | None] = job_title()
    weight: Mapped[Decimal | None] = percentage("Weight", uses=PAGE | WRITTEN)
    category: Mapped[str | None] = text("Category", 80, uses=PICKED | WRITTEN)
    how_measured: Mapped[str | None] = text(
        "How it is measured", 500, uses=Use.PAGE | WRITTEN
    )
    active: Mapped[bool] = flag("Active", True, uses=PICKED | WRITTEN)


class GoalTemplate(Record):
    __tablename__ = "goal_templates"
    __table_args__ = (
        sa.CheckConstraint(
            "until_day IS NULL OR from_day IS NULL OR until_day >= from_day",
            name="ck_goal_templates_period",
        ),
        {"schema": SCHEMA},
    )
    __kind__ = list_kind("goal_template", "Goal template", ends="active")

    name: Mapped[str] = text("Name", 160, uses=FOUND | WRITTEN)
    result_area_id: Mapped[UUID | None] = link(
        "result_area", "Result area", uses=PICKED | WRITTEN
    )
    department_id: Mapped[UUID | None] = department("For department")
    job_title_id: Mapped[UUID | None] = job_title("For job title")
    sort: Mapped[str | None] = text("Kind", 80, uses=PICKED | WRITTEN)
    counted: Mapped[str] = choice("Way of counting", Counted, uses=PAGE | WRITTEN)
    often: Mapped[str] = choice("How often", Often, uses=PICKED | WRITTEN)
    target: Mapped[Decimal] = quantity("Target", minimum=None, uses=PAGE | WRITTEN)
    unit: Mapped[str | None] = text("Unit", 40, uses=PAGE | WRITTEN)
    weight: Mapped[Decimal | None] = percentage("Weight", uses=PAGE | WRITTEN)
    view: Mapped[str] = choice("View", View, uses=PICKED | WRITTEN)
    lower_is_better: Mapped[bool] = flag(
        "Lower is better", False, uses=Use.PAGE | WRITTEN
    )
    green_at: Mapped[Decimal | None] = percentage(
        "Achieved at percent", maximum=None, uses=Use.PAGE | WRITTEN
    )
    amber_at: Mapped[Decimal | None] = percentage(
        "On track from percent", maximum=None, uses=Use.PAGE | WRITTEN
    )
    from_day: Mapped[date | None] = day("From", uses=Use.PAGE | WRITTEN)
    until_day: Mapped[date | None] = day("Until", uses=Use.PAGE | WRITTEN)
    active: Mapped[bool] = flag("Active", True, uses=PICKED | WRITTEN)


class AppraisalTemplate(Record):
    __tablename__ = "appraisal_templates"
    __table_args__ = (
        sa.UniqueConstraint("tenant_id", "code", name="uq_appraisal_templates_code"),
        {"schema": SCHEMA},
    )
    __kind__ = list_kind(
        "appraisal_template",
        "Appraisal template",
        from_file="Set up, as a draft: a person puts it in use.",
        lifecycle=steps(
            "status",
            start=TemplateStatus.DRAFT.value,
            actions=(
                action(
                    "use",
                    "Use",
                    right=SETTINGS,
                    from_states=("draft",),
                    to="active",
                    undone_by="change_again",
                ),
                action(
                    "change_again",
                    "Change again",
                    right=SETTINGS,
                    from_states=("active",),
                    to="draft",
                    warns="Appraisals already made keep what they have.",
                    undone_by="use",
                ),
            ),
        ),
        ends=kept("Appraisals point at it; 'Change again' takes it out of use."),
    )

    code: Mapped[str] = text("Code", 40, uses=FOUND | Use.CREATE)
    name: Mapped[str] = text("Name", 160, uses=FOUND | WRITTEN)
    department_id: Mapped[UUID | None] = department("For department")
    job_title_id: Mapped[UUID | None] = job_title("For job title")
    highest_score: Mapped[int | None] = whole(
        "Highest score", minimum=1, uses=PAGE | WRITTEN
    )
    status: Mapped[str] = choice("Status", TemplateStatus, uses=PICKED)


class TemplateArea(Record):
    __tablename__ = "template_areas"
    __table_args__ = (
        sa.UniqueConstraint(
            "tenant_id", "template_id", "line", name="uq_template_areas_line"
        ),
        {"schema": SCHEMA},
    )
    __kind__ = kind(
        "template_area",
        "Result area of a template",
        read="performance.template_area.read",
        change=SETTINGS,
        lifecycle=none("its template's"),
        sees=THROUGH_PARENT,
        parent="template_id",
        numbered=True,
        title="line",
        ends=removed_only("when its template is a draft"),
    )

    template_id: Mapped[UUID] = link(
        "appraisal_template", "Template", uses=PAGE | Use.CREATE
    )
    line: Mapped[int] = whole("Line", uses=PAGE)
    result_area_id: Mapped[UUID] = link(
        "result_area", "Result area", uses=PAGE | WRITTEN
    )
    weight: Mapped[Decimal] = percentage("Weight", uses=PAGE | WRITTEN)


def _not_hundred(locked: Any, row: AppraisalTemplate) -> str | None:
    db = sa.orm.object_session(row)
    assert db is not None
    total = db.scalar(
        sa.select(sa.func.coalesce(sa.func.sum(TemplateArea.weight), 0)).where(
            TemplateArea.tenant_id == row.tenant_id, TemplateArea.template_id == row.id
        )
    )
    if Decimal(total or 0) != 100:
        return f"The weights make {Decimal(total or 0):f}, not 100."
    return None


TEMPLATE_STEPS: dict[str, Step] = {"use": Step(blocked=_not_hundred)}


def templates_for(
    db: Session, tenant_id: UUID, job: UUID | None, dept: UUID | None
) -> Any:
    """The template in use for a job title, else for a department, else for
    everybody; ``None`` where none fits or two do."""
    rows = list(
        db.scalars(
            sa.select(AppraisalTemplate).where(
                AppraisalTemplate.tenant_id == tenant_id,
                AppraisalTemplate.status == "active",
            )
        )
    )
    for found in (
        [r for r in rows if job and r.job_title_id == job],
        [r for r in rows if dept and not r.job_title_id and r.department_id == dept],
        [r for r in rows if not r.job_title_id and not r.department_id],
    ):
        if found:
            return found[0] if len(found) == 1 else None
    return None
