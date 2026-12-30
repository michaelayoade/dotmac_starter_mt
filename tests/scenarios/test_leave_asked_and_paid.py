"""Leave is asked for and approved, and unused days are asked to be paid: more
than the company allows is refused, and what is approved leaves the balance.
HR's officer and manager hold what the standard pack gives them. Written new,
not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from dotmac_people import work
from dotmac_people.records import Cause, LeaveEncashment, LeaveRequest, LeaveStatus
from dotmac_people.settings import ENCASH_DAYS_A_YEAR
from sqlalchemy import select

from tests.scenarios.browser import browsers
from tests.scenarios.hired_staff import (
    HR_MANAGER,
    HR_OFFICER,
    address_of,
    employed,
    own_address,
)
from tests.scenarios.journey import Held, act, carry_out, make
from tests.scenarios.outgoing_mail import mail_server
from tests.scenarios.people import Cast, sees
from tests.scenarios.staff_browser import chooses_and_signs_in, mailed_link
from tests.scenarios.test_leave_to_payslip import _next_weekday

_MINE = "/admin/staff-work/me"

__all__ = ["own_address"]


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E64")
def test_leave_is_approved_and_unused_days_paid(
    cast: Cast, database: dict[str, str], own_address: None
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    year = datetime.now(UTC).year
    day = _next_weekday(datetime.now(UTC).date() + timedelta(days=1))
    employed(cast, held, key, "employee", joined_on=f"{year - 2}-01-01")
    address = address_of(held, "employee")

    def kind_of_leave(name: str, given: dict[str, str]) -> None:
        with cast.acting(*HR_MANAGER) as ctx:
            make(ctx, held, f"{key}:{name}", name, "leave_type", given=given)

    def give(name: str, of_year: int) -> None:
        with cast.acting(*HR_MANAGER) as ctx:
            act(
                ctx,
                held,
                f"{key}:{name}:days",
                "employee",
                "employee",
                "leave_days",
                values={
                    "leave_kind": held.ids[name],
                    "leave_year": str(of_year),
                    "day_count": "10",
                    "cause": Cause.GRANT.value,
                },
            )

    kind_of_leave("leave_type", {"code": f"AL{held.run[:5]}", "name": "Annual leave"})
    give("leave_type", day.year)

    # asked by the person on their own page, approved by HR's manager
    with mail_server(cast, database) as mail, browsers(cast) as another:
        mine = another()
        chooses_and_signs_in(cast, mine, mailed_link(mail, address), address)
        asked_leave = mine.send(
            mine.open(_MINE),
            _MINE,
            action="ask",
            leave_type=held.ids["leave_type"],
            first=day.isoformat(),
            last=day.isoformat(),
        )
        assert asked_leave.status_code == 303, "the leave was not asked for"
    with cast.acting(*HR_MANAGER) as ctx:
        held.ids["leave"] = str(
            ctx.db.scalars(
                select(LeaveRequest.id).where(
                    LeaveRequest.tenant_id == ctx.tenant_id,
                    LeaveRequest.employee_id == UUID(held.ids["employee"]),
                )
            ).one()
        )
        sees(ctx, "leave_request", held.ids["leave"])
        carry_out(
            ctx,
            LeaveRequest,
            "approve",
            UUID(held.ids["leave"]),
            key=f"{key}:leave:approve",
        )
    with cast.acting(*HR_MANAGER) as ctx:
        row = ctx.db.get(LeaveRequest, UUID(held.ids["leave"]))
        assert row.status == LeaveStatus.APPROVED, "the leave is left undecided"

    with cast.acting(*HR_MANAGER) as ctx:
        upsert_by_key(
            ctx.db,
            ENCASH_DAYS_A_YEAR.domain,
            ENCASH_DAYS_A_YEAR.key,
            "3",
            tenant_id=ctx.tenant_id,
        )
    kind_of_leave(
        "paid_type",
        {
            "code": f"PL{held.run[:5]}",
            "name": "Leave that may be paid",
            "paid_while_employed": "true",
        },
    )
    give("paid_type", year)

    def asked(name: str, days: str) -> UUID:
        with cast.acting(*HR_OFFICER) as ctx:
            make(
                ctx,
                held,
                f"{key}:{name}",
                name,
                "leave_encashment",
                given={
                    "employee_id": held.ids["employee"],
                    "leave_type_id": held.ids["paid_type"],
                    "year": str(year),
                    "days": days,
                },
            )
        return UUID(held.ids[name])

    def left() -> Decimal:
        with cast.acting(*HR_OFFICER) as ctx:
            return work.balance(
                ctx.db,
                ctx.tenant_id,
                UUID(held.ids["employee"]),
                UUID(held.ids["paid_type"]),
                year,
            )

    too_many = asked("too_many", "4")
    with (
        pytest.raises(
            ConflictError, match=r"At most 3 days a year are paid this way\."
        ),
        cast.acting(*HR_MANAGER) as ctx,
    ):
        carry_out(ctx, LeaveEncashment, "approve", too_many, key=f"{key}:too-many")
    assert left() == 10

    payout = asked("payout", "3")
    with cast.acting(*HR_MANAGER) as ctx:
        carry_out(ctx, LeaveEncashment, "approve", payout, key=f"{key}:pay-out")
    assert left() == 7, "the days paid can still be taken"
    # taken back before payroll pays it: the days return
    with cast.acting(*HR_OFFICER) as ctx:
        carry_out(ctx, LeaveEncashment, "cancel", payout, key=f"{key}:cancel")
    assert left() == 10
