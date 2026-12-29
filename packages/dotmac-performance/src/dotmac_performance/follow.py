"""A goal's value by itself.

A personal goal is read as the person it is about, with the rights that person
has that day; without them, or with the measure's module off, it is not
measured. What wasn't measured is never zero: nothing is added then.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.datasets import STAFF, Viewer
from dotmac_kernel.deps import authorize_party
from dotmac_kernel.display import company_zone
from dotmac_kernel.jobs import JobOutcome
from dotmac_kernel.lists import ListContext
from dotmac_kernel.measures import MeasureRefused, read
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.records import EntriesSection, Entry, EntryLink
from dotmac_people import (
    person_for_employee,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_performance import appeals
from dotmac_performance.asks import words
from dotmac_performance.goals import MEASURING, Goal, Noted, add_value
from dotmac_performance.measured import comes_by_itself, staff_measures
from dotmac_performance.rounds import remind

_MOST_SHOWN = 500
NOT_MEASURED = "not measured"


def _party_of(db: Session, goal: Goal) -> UUID | None:
    person = person_for_employee(
        db, scope=TenantScope(goal.tenant_id), employee_id=goal.employee_id
    )
    return None if person is None else person.party_id


def _read(db: Session, goal: Goal, viewer: Viewer, about: UUID, today: date) -> Any:
    """The reading over the goal's days so far, or None for not measured."""
    if today < goal.from_day:
        return None
    try:
        return read(
            db,
            goal.tenant_id,
            viewer,
            goal.measure_code,
            first=goal.from_day,
            last=min(goal.until_day, today),
            zone=company_zone(db, goal.tenant_id),
            person_id=about,
        )
    except MeasureRefused:
        return None


def _as_the_person(db: Session, goal: Goal) -> Viewer | None:
    party_id = _party_of(db, goal)
    if party_id is None:
        return None
    party = db.get(Party, party_id)
    tenant = db.get(Tenant, goal.tenant_id)
    if party is None or tenant is None or not party.is_active:
        return None

    def holds(right: str) -> bool:
        return authorize_party(db, tenant=tenant, party=party, code=right)

    return Viewer(party_id, holds, STAFF, db=db)


def bring(db: Session, goal: Goal, today: date) -> bool:
    """Add the measured value where it differs from the newest one. The caller
    holds the goal locked."""
    if not goal.measure_code or not comes_by_itself(goal.measure_code):
        return False
    viewer = _as_the_person(db, goal)
    if viewer is None:
        return False
    reading = _read(db, goal, viewer, viewer.person_id, today)
    if reading is None or reading.value is None:
        return False
    value = Decimal(reading.value).quantize(Decimal("0.000001"))
    if goal.achieved is not None and goal.achieved == value:
        return False
    add_value(
        db,
        goal,
        value=value,
        on=min(goal.until_day, today),
        how=Noted.SYSTEM,
        by_id=None,
    )
    return True


def measure_goals(db: Session, tenant_id: UUID, today: date) -> int:
    """Every running goal that follows a measure. Each is locked; one that
    somebody holds waits for the next run."""
    goals = db.scalars(
        select(Goal)
        .where(
            Goal.tenant_id == tenant_id,
            Goal.measure_code.is_not(None),
            Goal.status.in_(MEASURING),
        )
        .order_by(Goal.id)
        .with_for_update(skip_locked=True)
    ).all()
    return sum(bring(db, goal, today) for goal in goals)


def daily_job(db: Session, scope: Any, run_context: Any) -> JobOutcome:
    counted = reminded = 0
    if isinstance(scope, TenantScope):
        today = run_context.started_at.astimezone(
            company_zone(db, scope.tenant_id)
        ).date()
        counted = measure_goals(db, scope.tenant_id, today)
        reminded = remind(db, scope.tenant_id, today)
        appeals.tell_unread(db, scope.tenant_id, run_context.started_at)
    return JobOutcome(
        detail="done", counters={"goals": counted, "appraisals": reminded}
    )


def _behind(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    """The figure as the asker may read it, and the records behind it."""
    goal = ctx.db.get(Goal, UUID(record_id))
    if goal is None or goal.tenant_id != ctx.tenant_id or not goal.measure_code:
        return []
    measure = staff_measures().get(goal.measure_code)
    name = goal.measure_code if measure is None else str(measure.label)
    about = _party_of(ctx.db, goal)
    reading = None
    if measure is not None and about is not None:
        viewer = Viewer(UUID(ctx.actor_id), ctx.can, ctx.audience, db=ctx.db)
        today = ctx.now.astimezone(company_zone(ctx.db, ctx.tenant_id)).date()
        reading = _read(ctx.db, goal, viewer, about, today)
    said = NOT_MEASURED
    if reading is not None and reading.value is not None:
        said = f"{Decimal(reading.value):f} from {reading.number} records"
    head = [Entry("figure", ctx.now, "", f"{name}: {said}")] if not offset else []
    if reading is None:
        return head
    lines = reading.lines[offset : offset + min(limit, _MOST_SHOWN)]
    return head + [
        Entry(
            str(offset + number),
            line.at,
            "",
            f"{line.record_kind.replace('_', ' ').capitalize()}"
            + ("" if line.value is None else f": {line.value:f}"),
            link=EntryLink(kind=line.record_kind, id=line.record),
        )
        for number, line in enumerate(lines)
    ]


BEHIND = EntriesSection("behind", words("section.behind", "Measured from"), _behind)

__all__ = ["BEHIND", "bring", "daily_job", "measure_goals"]
