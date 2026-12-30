"""What waits for the pay office after pay was found wrong: a line on "To
decide" that stays until the thing is done."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from decimal import Decimal
from typing import Any
from uuid import UUID

from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Party
from dotmac_kernel.waiting import MINE, MyTeam, WorkItem, WorkRows
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_payroll import pay
from dotmac_payroll.records import Loan, PayCorrectionDone, Payslip, PayTakeBack


def name_of(db: Session, tenant_id: UUID, employee_ref: str) -> str:
    try:
        person = db.get(Party, UUID(employee_ref))
    except ValueError:
        return employee_ref
    if person is None or person.tenant_id != tenant_id:
        return employee_ref
    return person.display_name


def too_much_beside_net(row: PayTakeBack, currency: str) -> str:
    """The pension, tax and other lines of a take-back that are not the
    person's earnings; "" where there are none."""
    return ", ".join(
        f"{name} {currency} {Decimal(amount):,.2f}"
        for _component, _code, name, kind, amount in row.lines
        if kind != "earning" and Decimal(amount)
    )


def _figures(
    ctx: ListContext, view: str, holds: Callable[[Any], bool], team: MyTeam
) -> Sequence[WorkItem]:
    """Approved take-backs whose pension and tax nobody has said are right."""
    if view != MINE:
        return []
    db, tenant_id = ctx.db, ctx.tenant_id
    rows = db.execute(
        select(PayTakeBack, Loan)
        .join(Loan, (Loan.id == PayTakeBack.loan_id) & (Loan.tenant_id == tenant_id))
        .where(
            PayTakeBack.tenant_id == tenant_id,
            Loan.status == "paid_out",
            PayTakeBack.loan_id.not_in(
                select(PayCorrectionDone.loan_id).where(
                    PayCorrectionDone.tenant_id == tenant_id
                )
            ),
        )
        .order_by(PayTakeBack.period_start, Loan.id)
    ).all()
    return [
        WorkItem(
            source=FIGURES.code,
            record_id=str(loan.id),
            title=(
                f"{row.period_start:%B %Y}, "
                f"{name_of(db, tenant_id, loan.employee_ref)}: paid too much, "
                f"{said}. Correct the returns, then say so on the loan."
            ),
            kind="Pension and tax",
            held=view,
        )
        for row, loan in rows
        if (said := too_much_beside_net(row, loan.currency_code))
    ]


FIGURES = WorkRows(
    code="payroll.figures_to_set_right",
    rows=_figures,
    model=Loan,
    right="payroll.loan.change",
)


def _turn_back(
    ctx: ListContext, view: str, holds: Callable[[Any], bool], team: MyTeam
) -> Sequence[WorkItem]:
    """Take-backs withdrawn after pension and tax had been set right for
    them: the correction stands until somebody says it was turned back."""
    if view != MINE:
        return []
    db, tenant_id = ctx.db, ctx.tenant_id

    def said(turned_back: bool) -> Any:
        return select(PayCorrectionDone.loan_id).where(
            PayCorrectionDone.tenant_id == tenant_id,
            PayCorrectionDone.turned_back.is_(turned_back),
        )

    rows = db.execute(
        select(PayTakeBack, Loan)
        .join(Loan, (Loan.id == PayTakeBack.loan_id) & (Loan.tenant_id == tenant_id))
        .where(
            PayTakeBack.tenant_id == tenant_id,
            Loan.status == "dropped",
            PayTakeBack.loan_id.in_(said(False)),
            PayTakeBack.loan_id.not_in(said(True)),
        )
        .order_by(PayTakeBack.period_start, Loan.id)
    ).all()
    return [
        WorkItem(
            source=TURN_BACK.code,
            record_id=str(loan.id),
            title=(
                f"{row.period_start:%B %Y}, "
                f"{name_of(db, tenant_id, loan.employee_ref)}: the take-back was "
                "withdrawn. Turn the correction of "
                f"{too_much_beside_net(row, loan.currency_code)} back, then say so "
                "on the loan."
            ),
            kind="Pension and tax",
            held=view,
        )
        for row, loan in rows
    ]


TURN_BACK = WorkRows(
    code="payroll.figures_to_turn_back",
    rows=_turn_back,
    model=Loan,
    right="payroll.loan.change",
)


def _left(
    ctx: ListContext, view: str, holds: Callable[[Any], bool], team: MyTeam
) -> Sequence[WorkItem]:
    """Who has left and is due more than any payslip paid. The line goes when a
    payslip pays it, or when the leaving is older than "Months back"."""
    if view != MINE:
        return []
    db, tenant_id = ctx.db, ctx.tenant_id
    return [
        WorkItem(
            source=LEFT.code,
            record_id=str(one.payslip_id),
            title=(
                f"{name_of(db, tenant_id, one.employee_ref)}, left "
                f"{one.last_day:%Y-%m-%d}: {one.currency_code} {one.amount:,.2f} "
                f"more is due for {one.period_start:%B %Y}. "
                + (
                    "Make their final pay again."
                    if one.by_run
                    else "No run pays it: pay it by hand, then say so on that payslip. "
                    + pay.BOOKS_NOTHING
                )
            ),
            kind="Owed after leaving",
            held=view,
        )
        for one in pay.owed_after_leaving(db, tenant_id)
    ]


LEFT = WorkRows(
    code="payroll.owed_after_leaving",
    rows=_left,
    model=Payslip,
    right="payroll.run.propose",
)

__all__ = ["FIGURES", "LEFT", "TURN_BACK", "name_of", "too_much_beside_net"]
