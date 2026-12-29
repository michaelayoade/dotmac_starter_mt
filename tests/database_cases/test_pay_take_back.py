"""Pay found too high by a day of unpaid leave approved after it was paid.
Written, never run.

Rules, and what must stand in the tables:
- the take-back is drafted once, for the net, and approved once: two people at
  once approve it, one is refused;
- D-962: the pension paid too much is a line for the pay office until somebody
  says how it was set right; said twice at once, one is refused;
- D-988: what was written off counts as never taken: when the leave is taken
  back afterwards, the next pay is a plain month's, not one with it on top;
- without a write-off the same road pays the amount back once (the other side);
- D-989: a take-back withdrawn after its pension was set right is a line until
  somebody says the correction was turned back;
- D-957: somebody who left and is owed more of a paid month is a line for the
  pay office; noted as paid by hand by two at once, it is noted once.

Modules: payroll, people, accounting, banking. Switched on by the fixture:
taking changed days back. The second person of payroll is off.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import ROUND_DOWN, Decimal
from uuid import UUID

import pytest
from dotmac_payroll import office, pay
from dotmac_payroll.records import Loan, PayCorrectionDone, PayPaidByHand, Payslip
from sqlalchemy import func, select

from tests.database_cases.pay_take_back import (
    LENDER,
    NET,
    OFFICER,
    Payroll,
    cancel_leave,
    cancel_run,
    month,
    nets,
    paid_month,
    press,
    proposed_run,
    take_back,
    unpaid_day,
)
from tests.database_cases.shared import Press, at_once, every_right, needs
from tests.scenarios.hired_staff import HR_MANAGER
from tests.scenarios.journey import Held, act, carry_out, kind
from tests.scenarios.people import Cast


@pytest.fixture(autouse=True)
def composed() -> None:
    needs("payroll", "people", "accounting", "banking")


def _drafted(cast: Cast) -> tuple[Payroll, UUID, UUID, UUID]:
    """(company, the leave, the drafted take-back, the next month's run)."""
    made = paid_month(cast)
    leave = unpaid_day(made)
    run = proposed_run(made, "next", 1)
    loan, principal, status = take_back(made)
    assert status == "draft" and 0 < principal < NET
    return made, leave, loan, run


def _approve(made: Payroll, loan: UUID) -> None:
    with made.cast.staff("lender", LENDER) as ctx:
        press(made, ctx, loan, "approve")


def _lines_of(made: Payroll, rows: object, loan: UUID) -> int:
    """How many lines of the pay office's ``rows`` name this take-back."""
    with made.cast.staff("lender", LENDER) as ctx:
        found = rows.rows(ctx, "mine", lambda _: True, None)  # type: ignore[attr-defined]
        return sum(1 for item in found if item.record_id == str(loan))


def _said(made: Payroll, loan: UUID) -> int:
    with made.cast.staff("lender", LENDER) as ctx:
        return ctx.db.scalar(
            select(func.count())
            .select_from(PayCorrectionDone)
            .where(
                PayCorrectionDone.tenant_id == ctx.tenant_id,
                PayCorrectionDone.loan_id == loan,
            )
        )


def test_two_people_approve_the_take_back_at_once(cast: Cast) -> None:
    made, _, loan, _ = _drafted(cast)
    cast.person("lender")
    cast.person("second lender")
    first, second, waited = at_once(
        cast,
        Press("lender", LENDER, lambda ctx: press(made, ctx, loan, "approve")),
        Press(
            "second lender",
            LENDER,
            lambda ctx: press(made, ctx, loan, "approve", again="2"),
        ),
    )
    assert waited, "the two never met: nothing is proven"
    assert first.error is None and second.error is not None, (first, second)
    assert take_back(made)[2] == "paid_out"


def test_the_pension_is_set_right_once(cast: Cast) -> None:
    """D-962."""
    made, _, loan, _ = _drafted(cast)
    assert _lines_of(made, office.FIGURES, loan) == 0, "said before approval"
    _approve(made, loan)
    assert _lines_of(made, office.FIGURES, loan) == 1
    cast.person("lender")
    cast.person("second lender")

    def says(number: str):  # type: ignore[no-untyped-def]
        def work(ctx):  # type: ignore[no-untyped-def]
            press(
                made,
                ctx,
                loan,
                "figures_right",
                again=number,
                values={"how_set_right": f"Made-up return {number}"},
            )

        return work

    first, second, waited = at_once(
        cast,
        Press("lender", LENDER, says("1")),
        Press("second lender", LENDER, says("2")),
    )
    assert waited, "the two never met: nothing is proven"
    assert first.error is None and second.error is not None, (first, second)
    assert _said(made, loan) == 1
    assert _lines_of(made, office.FIGURES, loan) == 0


@pytest.mark.parametrize("written_off", [True, False], ids=["written off", "owed"])
def test_days_given_back_after_the_take_back(cast: Cast, written_off: bool) -> None:
    """D-988, and its other side."""
    made, leave, loan, drafted_run = _drafted(cast)
    _approve(made, loan)
    principal = take_back(made)[1]
    cancel_run(made, drafted_run)
    if written_off:
        with cast.staff("lender", LENDER) as ctx:
            press(made, ctx, loan, "write_off", reason="Made-up: a loss")
    cancel_leave(made, every_right(cast), leave)
    run = proposed_run(made, "after", 1)
    (net,) = nets(made, run)
    if written_off:
        assert net == NET, f"what was never taken is paid: {net - NET} on top"
        return
    # the month's instalment is taken and all of the take-back given back
    with cast.staff("lender", LENDER) as ctx:
        months = ctx.db.get_one(Loan, loan).months
    assert months == 3
    part = (principal / months).quantize(Decimal("0.01"), ROUND_DOWN)
    assert net == NET + principal - part, net
    if month(1)[0].year != datetime.now(UTC).year:
        pytest.skip("the books are open for this year only: what stays owed unproven")
    for step in ("approve", "post"):
        with cast.staff("pay officer", OFFICER) as ctx:
            carry_out(
                ctx,
                kind("payroll_run").model,
                step,
                run,
                key=f"{made.key}:after:{step}",
            )
    with cast.staff("lender", LENDER) as ctx:
        assert pay.owed(ctx.db, ctx.db.get_one(Loan, loan)) == principal - part


def test_a_withdrawn_take_back_asks_for_the_correction_back(cast: Cast) -> None:
    """D-989."""
    made, _, loan, drafted_run = _drafted(cast)
    _approve(made, loan)
    cancel_run(made, drafted_run)
    with cast.staff("lender", LENDER) as ctx:
        press(made, ctx, loan, "figures_right", values={"how_set_right": "June lower"})
    with cast.staff("lender", LENDER) as ctx:
        press(made, ctx, loan, "withdraw_approval")
    assert take_back(made)[2] == "dropped"
    assert _lines_of(made, office.TURN_BACK, loan) == 1
    with cast.staff("lender", LENDER) as ctx:
        press(
            made,
            ctx,
            loan,
            "figures_right",
            again="turned",
            values={"how_set_right": "Turned back"},
        )
    assert _lines_of(made, office.TURN_BACK, loan) == 0
    assert _said(made, loan) == 2


def test_a_leaver_owed_more_is_told_and_paid_once(cast: Cast) -> None:
    """D-957: a day taken off the month is given back after the pay, and the
    person has left, so no later payslip carries it."""
    today = datetime.now(UTC).date()
    if today.day < 3:
        pytest.skip("needs two days of this month behind today")
    leaves: list[UUID] = []
    made = paid_month(cast, lambda m: leaves.append(unpaid_day(m)), joined=1)
    cancel_leave(made, every_right(cast), leaves[0])
    held = Held()
    held.ids["employee"] = made.held.ids["employee"]
    with cast.acting(*HR_MANAGER) as ctx:
        ending = {
            "last_day": (today - timedelta(days=1)).isoformat(),
            "how": "resigned",
            "why": "",
        }
        act(
            ctx,
            held,
            f"{made.key}:end",
            "employee",
            "employee",
            "end_employment",
            values=ending,
        )
    with cast.staff("pay officer", OFFICER) as ctx:
        slip = ctx.db.scalars(
            select(Payslip.id).where(
                Payslip.tenant_id == ctx.tenant_id,
                Payslip.employee_ref == str(made.person),
            )
        ).one()
        lines = office.LEFT.rows(ctx, "mine", lambda _: True, None)
        assert [x.record_id for x in lines] == [str(slip)], "nobody hears of it"
    payer = OFFICER | {"payroll.run.pay"}

    def noted(number: str):  # type: ignore[no-untyped-def]
        def work(ctx):  # type: ignore[no-untyped-def]
            carry_out(
                ctx,
                Payslip,
                "paid_by_hand",
                slip,
                key=f"{made.key}:hand:{number}",
                values={"reference": f"Made-up {number}"},
            )

        return work

    cast.person("pay officer")
    cast.person("second officer")
    first, second, waited = at_once(
        cast,
        Press("pay officer", payer, noted("1")),
        Press("second officer", payer, noted("2")),
    )
    assert waited, "the two never met: nothing is proven"
    assert first.error is None and second.error is not None, (first, second)
    with cast.staff("pay officer", OFFICER) as ctx:
        assert (
            ctx.db.scalar(
                select(func.count())
                .select_from(PayPaidByHand)
                .where(PayPaidByHand.tenant_id == ctx.tenant_id)
            )
            == 1
        )
        assert office.LEFT.rows(ctx, "mine", lambda _: True, None) == []
