"""The weekly meeting report of a department. A submitted report is locked;
its head is told once. A to-do becomes a task where projects is on."""

from __future__ import annotations

from datetime import date, datetime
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
    asked,
    choice,
    day,
    kept,
    kind,
    link,
    moment,
    none,
    removed_only,
    steps,
    text,
    whole,
)
from dotmac_kernel.record_actions import Act, Step
from dotmac_kernel.record_numbers import numbered
from sqlalchemy.orm import Mapped

from dotmac_performance.lists import (
    PAGE,
    PICKED,
    SCHEMA,
    WRITTEN,
    department,
    employee,
)
from dotmac_performance.notices import REPORT_SENT, tell

READ = "performance.meeting_report.read"
CHANGE = "performance.meeting_report.change"


class ReportStatus(StrEnum):
    DRAFT = "draft"
    SUBMITTED = "submitted"


class Presence(StrEnum):
    INVITED = "invited"
    PRESENT = "present"
    ABSENT = "absent"
    EXCUSED = "excused"


class TodoStatus(StrEnum):
    OPEN = "open"
    DONE = "done"


class MeetingReport(Record):
    __tablename__ = "meeting_reports"
    __table_args__ = (
        sa.Index("ix_meeting_reports_department", "tenant_id", "department_id"),
        {"schema": SCHEMA},
    )
    __kind__ = kind(
        "meeting_report",
        "Weekly meeting report",
        read=READ,
        change=CHANGE,
        title="number",
        lifecycle=steps(
            "status",
            start="draft",
            actions=(
                action(
                    "submit",
                    "Submit",
                    right=CHANGE,
                    from_states=("draft",),
                    to="submitted",
                    warns="A submitted report is locked.",
                    undone_by="reopen",
                ),
                action(
                    "reopen",
                    "Reopen",
                    right=CHANGE,
                    from_states=("submitted",),
                    to="draft",
                    reason=True,
                    undone_by="submit",
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        never_from_file=(
            "Written after the meeting it reports. Nobody has a file of these."
        ),
        ends=kept("The account of a meeting that was held."),
    )

    number: Mapped[str] = numbered("Number", series="meeting_report", prefix="WMR")
    department_id: Mapped[UUID | None] = department()
    head_id: Mapped[UUID | None] = employee("Head", PICKED | WRITTEN)
    week: Mapped[int] = whole("Week", minimum=1, uses=PICKED | WRITTEN)
    held_at: Mapped[datetime | None] = moment("Held", uses=PAGE | WRITTEN)
    made_by_id: Mapped[UUID | None] = employee("Made by", PICKED | WRITTEN)
    purpose: Mapped[str | None] = text("Purpose", uses=Use.PAGE | WRITTEN)
    discussed: Mapped[str | None] = text("Discussed", uses=Use.PAGE | WRITTEN)
    decisions: Mapped[str | None] = text("Decisions", uses=Use.PAGE | WRITTEN)
    risks: Mapped[str | None] = text("Risks and help needed", uses=Use.PAGE | WRITTEN)
    next_week: Mapped[str | None] = text("To next week", uses=Use.PAGE | WRITTEN)
    status: Mapped[str] = choice("Status", ReportStatus, uses=PICKED)


def _line(code: str, name: str, title: str, lifecycle: Any, ends: Any = "") -> Any:
    return kind(
        code,
        name,
        read=f"performance.{code}.read",
        change=CHANGE,
        lifecycle=lifecycle,
        sees=THROUGH_PARENT,
        parent="report_id",
        line="line",
        numbered=True,
        title=title,
        ends=ends,
    )


class MeetingAttendee(Record):
    __tablename__ = "meeting_attendees"
    __table_args__ = (
        sa.UniqueConstraint(
            "tenant_id", "report_id", "line", name="uq_meeting_attendees_line"
        ),
        {"schema": SCHEMA},
    )
    __kind__ = _line(
        "meeting_attendee",
        "Present",
        "name",
        none("a line of its report"),
        ends=removed_only("when its report is still a draft"),
    )

    report_id: Mapped[UUID] = link("meeting_report", "Report", uses=PAGE | Use.CREATE)
    line: Mapped[int] = whole("Line", uses=PAGE)
    employee_id: Mapped[UUID | None] = employee("Staff member", PAGE | WRITTEN)
    name: Mapped[str | None] = text("Name (if not staff)", 200, uses=PAGE | WRITTEN)
    role: Mapped[str | None] = text("Role", 120, uses=PAGE | WRITTEN)
    presence: Mapped[str] = choice("Presence", Presence, uses=PAGE | WRITTEN)


class MeetingTodo(Record):
    __tablename__ = "meeting_todos"
    __table_args__ = (
        sa.UniqueConstraint(
            "tenant_id", "report_id", "line", name="uq_meeting_todos_line"
        ),
        {"schema": SCHEMA},
    )
    __kind__ = _line(
        "meeting_todo",
        "To do",
        "what",
        steps(
            "status",
            start="open",
            open={"*": ("open", "done")},
            actions=(
                action(
                    "done",
                    "Done",
                    right=CHANGE,
                    from_states=("open",),
                    to="done",
                    undone_by=(
                        "can't be undone, because it records that the thing was done"
                    ),
                ),
                action(
                    "make_task",
                    "Make a task",
                    right=CHANGE,
                    from_states=("open",),
                    asks={"projects.task.create": asked(fill={"title": "what"})},
                    needs=True,
                    undone_by=(
                        "can't be undone, because the task it makes is "
                        "cancelled on the task itself"
                    ),
                ),
            ),
        ),
        ends=removed_only("when its report is still a draft"),
    )

    report_id: Mapped[UUID] = link("meeting_report", "Report", uses=PAGE | Use.CREATE)
    line: Mapped[int] = whole("Line", uses=PAGE)
    what: Mapped[str] = text("What", 500, uses=PAGE | WRITTEN)
    who_id: Mapped[UUID | None] = employee("Who", PICKED | WRITTEN)
    before: Mapped[date | None] = day("Before", uses=PICKED | WRITTEN)
    status: Mapped[str] = choice("Status", TodoStatus, uses=PICKED)


def _submit(locked: Any, row: MeetingReport, value: Act, now: datetime) -> list[Any]:
    db = sa.orm.object_session(row)
    assert db is not None
    tell(db, row.tenant_id, REPORT_SENT, row.head_id, str(row.id), number=row.number)
    return []


REPORT_STEPS: dict[str, Step] = {"submit": Step(rule=_submit)}


__all__ = [
    "REPORT_STEPS",
    "MeetingAttendee",
    "MeetingReport",
    "MeetingTodo",
]
