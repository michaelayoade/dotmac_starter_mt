"""Approved leave, for the company calendar: the requests the reader's leave
list shows, or everybody's name and days where the company lets colleagues see
who is away."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from types import SimpleNamespace
from typing import Final
from uuid import UUID

from dotmac_kernel.contributions import Partner
from dotmac_kernel.models import Party
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_people.leave_steps import DECIDE, asked_of_me
from dotmac_people.models import Employee
from dotmac_people.records import LeaveRequest, LeaveStatus
from dotmac_people.settings import COLLEAGUES_SEE_AWAY, SEE_AWAY


class _Leave:
    label = "Leave"
    right = SEE_AWAY
    #: The calendar passes who is reading.
    asks_viewer = True

    def days(
        self,
        db: Session,
        tenant_id: UUID,
        first: date,
        last: date,
        *,
        party_id: UUID | None = None,
        holds: Callable[[str], bool] | None = None,
    ) -> list[tuple[date, str]]:
        """One line per request, on its first day in the window: name and days,
        never the kind or the reason."""
        theirs = []
        if not resolve(db, COLLEAGUES_SEE_AWAY, tenant_id=tenant_id):
            # as the leave list: nothing without its right, and then what is
            # asked of them unless they decide for anyone
            if holds is None or not holds("people.leave.read"):
                return []
            if not holds(DECIDE):
                if party_id is None:
                    return []
                theirs = [asked_of_me(SimpleNamespace(person_id=party_id))]
        rows = db.execute(
            select(LeaveRequest.from_day, LeaveRequest.until_day, Party.display_name)
            .join(
                Employee,
                (Employee.tenant_id == LeaveRequest.tenant_id)
                & (Employee.id == LeaveRequest.employee_id),
            )
            .join(
                Party,
                (Party.tenant_id == Employee.tenant_id)
                & (Party.id == Employee.party_id),
            )
            .where(
                LeaveRequest.tenant_id == tenant_id,
                LeaveRequest.status == LeaveStatus.APPROVED,
                LeaveRequest.from_day <= last,
                LeaveRequest.until_day >= first,
                *theirs,
            )
            .order_by(LeaveRequest.from_day)
            .limit(200)
        )
        found = []
        for row in rows:
            until = row.until_day
            back = f", to {until.isoformat()}" if until > row.from_day else ""
            found.append((max(row.from_day, first), f"{row.display_name}{back}"))
        return found


CALENDAR_LEAVE: Final = Partner("people.leave", _Leave())
