"""A month's days and hours confirmed, paid on and taken back: work out,
confirm, propose, post, reverse the payslip. The figures are used by the posting
and confirmed again after the reversal. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime
from uuid import UUID

import pytest
from dotmac_kernel.list_action import run_action
from dotmac_kernel.testing.kind_conformance import World
from dotmac_payroll import month_figures
from dotmac_payroll.records import MonthFigures, Payslip
from sqlalchemy import select

from tests.scenarios.journey import Held, carry_out, kind
from tests.scenarios.people import Cast
from tests.scenarios.test_new_employee import _walk

#: Who works out and confirms a month, by the pack.
PAYROLL = ("payroll", "payroll")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _confirms(cast: Cast, held: Held, key: str, person: UUID) -> None:
    """The list's "Work out a month", then the row's "Confirm"."""
    with cast.acting(*PAYROLL) as ctx:
        run_action(
            ctx,
            kind("month_figures").kind.declared.spec,
            "work_out_month",
            "",
            {"month_of": datetime.now(UTC).date().isoformat()},
            None,
            key=f"{key}:work-out",
        )
    with cast.acting(*PAYROLL) as ctx:
        row = ctx.db.scalars(
            select(MonthFigures.id).where(MonthFigures.employee_ref == str(person))
        ).one()
        carry_out(ctx, MonthFigures, "confirm", row, key=f"{key}:figures")
        held.ids["figures"] = str(row)


def test_the_confirmed_month_is_posted_and_taken_back(
    cast: Cast, monkeypatch: pytest.MonkeyPatch
) -> None:
    # days are confirmed once the month is over: the walk pays the running month
    # (its books are this year's), so only that one clock is moved on
    later = date(datetime.now(UTC).year + 1, 1, 1)
    monkeypatch.setattr(month_figures, "company_day", lambda *a: later)
    used: list[UUID] = []

    def takes_back(cast: Cast, held: Held, person: UUID) -> None:
        with cast.acting("finance", "head_of_finance") as ctx:
            slip = ctx.db.scalars(
                select(Payslip).where(Payslip.employee_ref == str(person))
            ).one()
            row = ctx.db.get(MonthFigures, UUID(held.ids["figures"]))
            assert row.status == "used" and row.payslip_id == slip.id
            carry_out(
                ctx,
                Payslip,
                "reverse",
                slip.id,
                key=f"figures:{slip.id}",
                reason="walk",
            )
            ctx.db.refresh(row)
            assert row.status == "confirmed" and row.payslip_id is None
            used.append(row.id)

    _walk(cast, before_the_run=_confirms, after_pay=takes_back)
    assert used
