"""From a leave request to the payslip: the employee asks, the one person who
runs the company grants days and approves, the month's run pays them and they
see their payslip.

The employee is somebody else than that person: whether one's own leave can be
approved is test_no_second_person's. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_kernel.testing.kind_conformance import World
from dotmac_payroll.records import Payslip
from dotmac_people import work
from dotmac_people.records import Cause, LeaveRequest, LeaveStatus
from sqlalchemy import select

from tests.scenarios.journey import Held, carry_out, make
from tests.scenarios.people import Cast, sees
from tests.scenarios.roles import LEAVE_DESK, of
from tests.scenarios.test_new_employee import _walk


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _next_weekday(day: date) -> date:
    while day.weekday() > 4:
        day += timedelta(days=1)
    return day


def _takes_leave(cast: Cast, held: Held, key: str, person: UUID) -> None:
    today = datetime.now(UTC).date()
    day = _next_weekday(today + timedelta(days=1))
    with cast.staff("hr", of(LEAVE_DESK)) as ctx:
        make(
            ctx,
            held,
            f"{key}:leave_type",
            "leave_type",
            "leave_type",
            given={"code": f"AL{held.run[:5]}", "name": "Annual leave"},
        )
    with cast.staff("hr", of(LEAVE_DESK)) as ctx:
        work.move_days(
            ctx.db,
            tenant_id=ctx.tenant_id,
            actor=UUID(ctx.actor_id),
            employee_id=UUID(held.ids["employee"]),
            leave_type_id=UUID(held.ids["leave_type"]),
            year=day.year,
            days=Decimal(10),
            cause=Cause.GRANT,
        )
    with cast.staff("newcomer", frozenset()) as ctx:
        row = work.ask_leave(
            ctx.db,
            tenant_id=ctx.tenant_id,
            actor=person,
            employee_id=UUID(held.ids["employee"]),
            leave_type_id=UUID(held.ids["leave_type"]),
            first=day,
            last=day,
        )
        held.ids["leave"] = str(row.id)
    with cast.staff("hr", of(LEAVE_DESK)) as ctx:
        sees(ctx, "leave_request", held.ids["leave"])
        carry_out(
            ctx,
            LeaveRequest,
            "approve",
            UUID(held.ids["leave"]),
            key=f"{key}:leave:approve",
        )
    with cast.staff("newcomer", frozenset()) as ctx:
        row = ctx.db.get(LeaveRequest, UUID(held.ids["leave"]))
        assert row.status == LeaveStatus.APPROVED, "the leave is left undecided"


def _sees_the_payslip(cast: Cast, held: Held, person: UUID) -> None:
    with cast.staff("newcomer", frozenset()) as ctx:
        slip = ctx.db.scalars(
            select(Payslip).where(
                Payslip.tenant_id == ctx.tenant_id,
                Payslip.employee_ref == str(person),
            )
        ).one()
        assert slip.released == "yes", "the posted run's payslip is not released"
        sees(ctx, "payslip", slip.id)


def test_leave_is_taken_and_the_month_is_paid(cast: Cast) -> None:
    _walk(cast, before_the_run=_takes_leave, after_pay=_sees_the_payslip)
