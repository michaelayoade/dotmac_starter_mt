"""Answers the kernel's "who is employed here": a running employment, with a
sign-in or without. What a loan or pay offers."""

from __future__ import annotations

from datetime import date
from importlib import import_module
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.app_health import (
    NOT_WORKING,
    WORKING,
    HealthContext,
    HealthLine,
    HealthSection,
)
from dotmac_kernel.web_surfaces import LocalizedText

from dotmac_people import final_papers, work
from dotmac_people.contracts import EmployeeStatus
from dotmac_people.models import Employee
from dotmac_people.records import (
    LeaveRequest,
    LeaveStatus,
    Suspension,
)
from dotmac_people.still_here import closed_now


def counting(today: date) -> tuple[Any, ...]:
    """Of an employment: joined on or before today, and the last day not past."""
    return (
        Employee.date_of_joining <= today,
        sa.or_(Employee.date_of_leaving.is_(None), Employee.date_of_leaving >= today),
        sa.or_(
            Employee.status.notin_(work.ENDED), Employee.date_of_leaving.is_not(None)
        ),
    )


def at_work(today: date) -> tuple[Any, ...]:
    """Of a staff record: may work ``today``. Employed, through the last working
    day whatever is ordered for later; not suspended; and nobody has closed the
    access of this ending yet ("Close access now")."""
    suspended = sa.exists().where(
        Suspension.employee_id == Employee.id,
        Suspension.never_held.is_(False),
        Suspension.from_day <= today,
        sa.or_(Suspension.until_day.is_(None), Suspension.until_day >= today),
    )
    return (
        *counting(today),
        Employee.status.notin_((EmployeeStatus.DRAFT, EmployeeStatus.SUSPENDED)),
        ~suspended,
        ~closed_now(),
    )


def employed(db: Any, tenant_id: UUID) -> Any:
    """The party ids: joined on or before today and not ended."""
    return sa.select(Employee.party_id).where(
        Employee.tenant_id == tenant_id, *counting(work.day_of(db, tenant_id))
    )


def left(db: Any, tenant_id: UUID, day: date) -> Any:
    """The party ids whose last working day is before ``day``; somebody ended
    with no day said, or who never started, counts as gone."""
    return sa.select(Employee.party_id).where(
        Employee.tenant_id == tenant_id,
        sa.or_(
            Employee.date_of_leaving < day,
            Employee.date_of_leaving < Employee.date_of_joining,
            sa.and_(
                Employee.status.in_(work.ENDED), Employee.date_of_leaving.is_(None)
            ),
        ),
    )


def away(db: Any, tenant_id: UUID, day: date) -> Any:
    """The party ids off the whole of ``day`` on approved leave, or suspended."""
    on_leave = sa.select(LeaveRequest.employee_id).where(
        LeaveRequest.tenant_id == tenant_id,
        LeaveRequest.status == LeaveStatus.APPROVED,
        LeaveRequest.half_day.is_(False),
        LeaveRequest.from_day <= day,
        LeaveRequest.until_day >= day,
    )
    stood_down = sa.select(Suspension.employee_id).where(
        Suspension.tenant_id == tenant_id,
        Suspension.never_held.is_(False),
        Suspension.from_day <= day,
        sa.or_(Suspension.until_day.is_(None), Suspension.until_day >= day),
    )
    return sa.select(Employee.party_id).where(
        Employee.tenant_id == tenant_id,
        sa.or_(Employee.id.in_(on_leave), Employee.id.in_(stood_down)),
    )


def _domains_line(context: HealthContext) -> list[HealthLine]:
    """Without them a leaver's papers go nowhere, and only the sign-in address
    is left out of their messages as a customer."""
    assert context.tenant_id is not None
    said = final_papers.company_domains(context.db, context.tenant_id)
    if said:
        return [HealthLine("company mail domains", ", ".join(sorted(said)), WORKING)]
    return [
        HealthLine(
            "company mail domains",
            "not set: say them in the staff settings",
            NOT_WORKING,
        )
    ]


MAIL_DOMAINS = HealthSection(
    "people_mail_domains",
    LocalizedText("people.health.mail_domains", "Company mail domains"),
    _domains_line,
)


def install() -> None:
    """The kernel's question is build/role-pack's; until that is in the line
    there is nobody to answer."""
    try:
        road = import_module("dotmac_kernel.employment")
    except ModuleNotFoundError:
        return
    road.install_employment(
        road.EmploymentRoad(
            employed=employed,
            left=left,
            away=away,
            company_mail=final_papers.company_domains,
        )
    )
