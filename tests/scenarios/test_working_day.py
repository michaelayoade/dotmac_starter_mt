"""A working day: a member of staff checks in and checks out, and the day is kept.

The person is the one who runs the company, on its staff too. The arrival-area
step is test_check_in_place; the month's days reaching pay is
test_month_figures_to_payslip. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_kernel.display import company_day
from dotmac_kernel.models import Party
from dotmac_kernel.testing.commands import tenant_session
from dotmac_kernel.testing.kind_conformance import World
from dotmac_payroll import month_figures
from dotmac_payroll.records import MonthFigures
from dotmac_people import work
from dotmac_people.records import AttendanceCorrection, AttendanceDay
from sqlalchemy import select

from tests.scenarios.browser import browsers
from tests.scenarios.company import reporting_line
from tests.scenarios.hired_staff import (
    HR_OFFICER,
    address_of,
    employed,
    own_address,
)
from tests.scenarios.journey import Held
from tests.scenarios.outgoing_mail import mail_server
from tests.scenarios.people import Cast
from tests.scenarios.roles import HR
from tests.scenarios.staff_browser import (
    chooses_and_signs_in,
    mailed_link,
    mailed_links,
)
from tests.scenarios.test_month_figures_to_payslip import _confirms
from tests.scenarios.test_new_employee import _walk

_MINE = "/admin/staff-work/me"
_DECIDE = "/admin/staff-work/decide"

__all__ = ["own_address"]


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E61")
@pytest.mark.journey("J53")
def test_a_working_day(cast: Cast, database: dict[str, str], own_address: None) -> None:
    held = Held()
    key = f"walk:{held.run}"
    with cast.acting(*HR_OFFICER) as ctx:
        first = ctx.now.date().replace(day=1).isoformat()
    employed(cast, held, key, "employee", joined_on=first)
    address = address_of(held, "employee")
    with mail_server(cast, database) as mail, browsers(cast) as another:
        mine = another()
        chooses_and_signs_in(cast, mine, mailed_link(mail, address), address)
        for pressed in ("check_in", "check_out"):
            noted = mine.send(mine.open(_MINE), _MINE, action=pressed)
            assert noted.status_code == 303, pressed
    with cast.staff("hr", HR) as ctx:
        day = ctx.db.scalars(
            select(AttendanceDay).where(
                AttendanceDay.tenant_id == ctx.tenant_id,
                AttendanceDay.employee_id == UUID(held.ids["employee"]),
            )
        ).one()
        assert day.came_at and day.left_at, "the day is left open"


@pytest.mark.journey("J53")
def test_the_months_days_reach_pay(
    cast: Cast,
    database: dict[str, str],
    own_address: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A person checks in and out; the month's days are worked out from that,
    confirmed by Payroll, and the payslip stands on them."""
    # days are confirmed once the month is over: only that one clock is moved on
    later = date(datetime.now(UTC).year + 1, 1, 1)
    monkeypatch.setattr(month_figures, "company_day", lambda *a: later)
    seen: list[Decimal] = []

    def works_then_confirmed(cast: Cast, held: Held, key: str, person: UUID) -> None:
        with cast.acting(*HR_OFFICER) as ctx:
            address = ctx.db.get(Party, person).email
        # HR's hire sent the invitation: its letter leaves with the others
        with mail_server(cast, database) as mail, browsers(cast) as another:
            mine = another()
            chooses_and_signs_in(cast, mine, mailed_link(mail, address), address)
            for pressed in ("check_in", "check_out"):
                noted = mine.send(mine.open(_MINE), _MINE, action=pressed)
                assert noted.status_code == 303, pressed
        _confirms(cast, held, key, person)
        with cast.acting(*HR_OFFICER) as ctx:
            row = ctx.db.get(MonthFigures, UUID(held.ids["figures"]))
            assert row.present_days >= 1, "the day worked is not in the month"
            seen.append(row.present_days)

    def pay_stands_on_them(cast: Cast, held: Held, person: UUID) -> None:
        with cast.acting(*HR_OFFICER) as ctx:
            row = ctx.db.get(MonthFigures, UUID(held.ids["figures"]))
            assert row.status == "used" and row.payslip_id, "pay does not use them"

    _walk(cast, before_the_run=works_then_confirmed, after_pay=pay_stands_on_them)
    assert seen


@pytest.mark.journey("E61")
@pytest.mark.journey("J53")
def test_a_forgotten_day_is_asked_and_decided(
    cast: Cast, database: dict[str, str], own_address: None
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    today = _today(cast)
    first, last = today - timedelta(days=7), today - timedelta(days=1)
    _line(cast, held, key)
    worker = address_of(held, "line worker")
    lead = address_of(held, "line team lead")
    with mail_server(cast, database) as mail, browsers(cast) as another:
        links = mailed_links(mail, worker, lead)
        mine, theirs = another(), another()
        chooses_and_signs_in(cast, mine, links[0], worker)
        chooses_and_signs_in(cast, theirs, links[1], lead)
        asked = mine.send(
            mine.open(_MINE),
            _MINE,
            action="correct",
            first=first.isoformat(),
            last=last.isoformat(),
            explanation="Forgot to check in",
        )
        assert asked.status_code == 303, "no correction was asked"
        decided = theirs.send(theirs.open(_DECIDE), _DECIDE, verdict="approve")
        assert decided.status_code == 303, "not decided"
    with cast.acting("team lead", "team_lead") as ctx:
        noted = ctx.db.scalars(
            select(AttendanceDay).where(
                AttendanceDay.tenant_id == ctx.tenant_id,
                AttendanceDay.employee_id == UUID(held.ids["line:worker:employee"]),
            )
        ).all()
        assert noted, "no day is noted from the approved request"
        assert all(first <= day.on_day <= last for day in noted)


def _today(cast: Cast) -> date:
    """The company's day, as the product counts it."""
    with tenant_session(cast.engine, cast.organisation) as db:
        return company_day(db, cast.organisation, datetime.now(UTC))


def _line(cast: Cast, held: Held, key: str) -> dict[str, UUID]:
    """A worker under a team lead, both on the staff for a month."""
    return reporting_line(
        cast,
        held,
        key,
        ("worker", "staff"),
        ("team lead", "team_lead"),
        joined=_today(cast) - timedelta(days=30),
    )


def test_a_correction_is_not_decided_by_oneself_or_twice(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    me = _line(cast, held, key)["worker"]
    with cast.acting("worker", "staff") as ctx:
        work.ask_correction(
            ctx.db,
            tenant_id=ctx.tenant_id,
            actor=me,
            first=_today(cast) - timedelta(days=7),
            last=_today(cast) - timedelta(days=1),
            explanation="Forgot to check in",
        )

    def decide(name: str, role: str) -> None:
        with cast.acting(name, role) as ctx:
            asked = ctx.db.scalars(
                select(AttendanceCorrection).where(
                    AttendanceCorrection.tenant_id == ctx.tenant_id,
                    AttendanceCorrection.employee_id
                    == UUID(held.ids["line:worker:employee"]),
                )
            ).one()
            work.decide_correction(
                ctx.db,
                tenant_id=ctx.tenant_id,
                actor=UUID(ctx.actor_id),
                correction_id=asked.id,
                approve=True,
                any_of=ctx.can("people.attendance.decide"),
                manager=ctx.can("people.attendance.approve"),
            )

    with pytest.raises(work.Refused):
        decide("worker", "staff")
    decide("team lead", "team_lead")
    with pytest.raises(work.Refused):
        decide("team lead", "team_lead")
