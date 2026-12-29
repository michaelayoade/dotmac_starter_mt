"""Reminders of vehicle papers that are about to end and of vehicles whose next
service is due, by the messages road.

An application that has the templates module composes
``module_with_reminders`` in place of ``module``. Who is told is the notice's
rule, which an administrator sets; on which days is a setting."""

from __future__ import annotations

import sys
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import Contribution
from dotmac_kernel.display import company_day
from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.message_texts import MESSAGE_TEXTS_POINT, MessageText
from dotmac_kernel.settings_resolver import resolve
from dotmac_template_studio import NOTICE_POINT, NoticeType, raise_notice
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_assets.manifest import module
from dotmac_assets.models import Vehicle, VehiclePaper, VehicleService, VehicleStatus
from dotmac_assets.settings import PAPER_REMINDER_DAYS, SERVICE_REMINDER_DAYS

PAPER_ENDING: Final = NoticeType(
    code="assets.vehicle_paper_ending",
    label="Vehicle paper ending",
    variables=("plate", "paper", "number", "valid_until"),
    sample={
        "plate": "ABC-1",
        "paper": "Insurance",
        "number": "P-1",
        "valid_until": "2027-01-31",
    },
)

SERVICE_DUE: Final = NoticeType(
    code="assets.vehicle_service_due",
    label="Vehicle service due",
    variables=("plate", "work", "next_on"),
    sample={"plate": "ABC-1", "work": "Oil change", "next_on": "2027-01-31"},
)

_TEXTS: Final = (
    MessageText(
        PAPER_ENDING.code,
        "{plate}: {paper} ends on {valid_until}",
        "{paper} {number} of vehicle {plate} ends on {valid_until}.",
    ),
    MessageText(
        SERVICE_DUE.code,
        "{plate}: service due",
        "{work} for vehicle {plate} is due on {next_on}.",
    ),
)

#: An ended paper is still reminded of once, if it ended within this many days.
_LATE: Final = 30


def reminder_days(said: str) -> tuple[int, ...]:
    return tuple(
        sorted({int(part) for part in said.split(",") if part.strip().isdigit()})
    )


def mark_for(left: int, days: tuple[int, ...]) -> str | None:
    """Which reminder is due with ``left`` days to go; each is sent once."""
    if left < 0:
        return "ended"
    found = next((day for day in days if left <= day), None)
    return None if found is None else str(found)


def remind(db: Session, tenant_id: UUID, today: date) -> int:
    """Raise what is due today. Raising again adds nothing."""
    days = reminder_days(resolve(db, PAPER_REMINDER_DAYS, tenant_id=tenant_id))
    if not days:
        return 0
    found = db.execute(
        select(VehiclePaper, Vehicle)
        .join(
            Vehicle,
            (Vehicle.tenant_id == VehiclePaper.tenant_id)
            & (Vehicle.id == VehiclePaper.vehicle_id),
        )
        .where(
            VehiclePaper.tenant_id == tenant_id,
            VehiclePaper.valid_until >= today - timedelta(days=_LATE),
            VehiclePaper.valid_until <= today + timedelta(days=days[-1]),
            Vehicle.status != VehicleStatus.DISPOSED,
        )
    ).all()
    made = 0
    for paper, vehicle in found:
        mark = mark_for((paper.valid_until - today).days, days)
        if mark is None or _renewed(db, paper):
            continue
        made += raise_notice(
            db,
            tenant_id,
            PAPER_ENDING,
            key=f"assets.paper:{paper.id}:{paper.valid_until}:{mark}",
            values={
                "plate": vehicle.plate,
                "paper": paper.paper,
                "number": paper.number,
                "valid_until": paper.valid_until.isoformat(),
            },
            about=("vehicle", vehicle.id),
        )
    return made


def _renewed(db: Session, paper: Any) -> bool:
    return (
        db.scalar(
            select(VehiclePaper.id)
            .where(
                VehiclePaper.tenant_id == paper.tenant_id,
                VehiclePaper.vehicle_id == paper.vehicle_id,
                VehiclePaper.paper == paper.paper,
                VehiclePaper.valid_until > paper.valid_until,
            )
            .limit(1)
        )
        is not None
    )


def remind_services(db: Session, tenant_id: UUID, today: date) -> int:
    """The next service of a vehicle, as its latest service says it."""
    days = reminder_days(resolve(db, SERVICE_REMINDER_DAYS, tenant_id=tenant_id))
    if not days:
        return 0
    found = db.execute(
        select(VehicleService, Vehicle)
        .join(
            Vehicle,
            (Vehicle.tenant_id == VehicleService.tenant_id)
            & (Vehicle.id == VehicleService.vehicle_id),
        )
        .where(
            VehicleService.tenant_id == tenant_id,
            VehicleService.next_on >= today - timedelta(days=_LATE),
            VehicleService.next_on <= today + timedelta(days=days[-1]),
            Vehicle.status != VehicleStatus.DISPOSED,
        )
    ).all()
    made = 0
    for done, vehicle in found:
        assert done.next_on is not None
        mark = mark_for((done.next_on - today).days, days)
        if mark is None or _serviced_since(db, done):
            continue
        made += raise_notice(
            db,
            tenant_id,
            SERVICE_DUE,
            key=f"assets.service:{done.id}:{done.next_on}:{mark}",
            values={
                "plate": vehicle.plate,
                "work": done.summary,
                "next_on": done.next_on.isoformat(),
            },
            about=("vehicle", vehicle.id),
        )
    return made


def _serviced_since(db: Session, done: Any) -> bool:
    return (
        db.scalar(
            select(VehicleService.id)
            .where(
                VehicleService.tenant_id == done.tenant_id,
                VehicleService.vehicle_id == done.vehicle_id,
                VehicleService.done_on > done.done_on,
            )
            .limit(1)
        )
        is not None
    )


def reminders_job(db: Session, scope: Any, run_context: Any) -> Any:
    today = company_day(db, scope.tenant_id, datetime.now(UTC))
    made = remind(db, scope.tenant_id, today)
    made += remind_services(db, scope.tenant_id, today)
    # The outcome class belongs to the runner, which a module never imports.
    runner = sys.modules[type(run_context).__module__]
    return runner.JobOutcome(detail="reminded", counters={"messages": made})


module_with_reminders = replace(
    module,
    dependencies=(*module.dependencies, "template_studio"),
    contributions=(
        *module.contributions,
        Contribution(NOTICE_POINT, PAPER_ENDING),
        Contribution(NOTICE_POINT, SERVICE_DUE),
        *(Contribution(MESSAGE_TEXTS_POINT, text) for text in _TEXTS),
    ),
    jobs=(
        *module.jobs,
        JobSpec(
            code="assets.paper_reminders",
            handler="dotmac_assets.reminders:reminders_job",
            plane="tenant",
            interval_seconds=86_400,
            max_interval_seconds=86_400,
            description="Remind of ending vehicle papers and services that are due.",
        ),
    ),
)

__all__ = [
    "PAPER_ENDING",
    "SERVICE_DUE",
    "mark_for",
    "module_with_reminders",
    "remind",
    "remind_services",
]
