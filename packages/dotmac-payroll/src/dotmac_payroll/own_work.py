"""Said on the page to who made a thing, or is paid by it, before they approve
it: a warning. Whether they may is the second-person setting."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from dotmac_kernel.dataset_query import computed
from dotmac_kernel.models import Party
from sqlalchemy import select

from dotmac_payroll.models import PayrollCalculation, PayrollRun
from dotmac_payroll.records import Loan, MonthFigures, PayAccount

MADE = "You made this yourself"
PAYS = "It pays you"
BOTH = "You made this yourself and it pays you"


def _said(made: bool, pays: bool) -> str:
    return BOTH if made and pays else MADE if made else PAYS if pays else ""


def _run(db: Any, scope: Any, ids: Sequence[Any], viewer: Any) -> dict[Any, str]:
    mine = set(
        db.scalars(
            select(PayrollCalculation.run_id).where(
                PayrollCalculation.tenant_id == scope.tenant_id,
                PayrollCalculation.run_id.in_(ids),
                PayrollCalculation.employee_ref == str(viewer.person_id),
            )
        )
    )
    makers = dict(
        db.execute(
            select(PayrollRun.id, PayrollRun.created_by_id).where(
                PayrollRun.tenant_id == scope.tenant_id, PayrollRun.id.in_(ids)
            )
        ).all()
    )
    return {i: _said(makers.get(i) == viewer.person_id, i in mine) for i in ids}


def _loan(db: Any, scope: Any, ids: Sequence[Any], viewer: Any) -> dict[Any, str]:
    rows = db.execute(
        select(Loan.id, Loan.made_by, Loan.employee_ref).where(
            Loan.tenant_id == scope.tenant_id, Loan.id.in_(ids)
        )
    ).all()
    return {
        i: _said(by == viewer.person_id, who == str(viewer.person_id))
        for i, by, who in rows
    }


def _account(db: Any, scope: Any, ids: Sequence[Any], viewer: Any) -> dict[Any, str]:
    rows = db.execute(
        select(
            PayAccount.id, PayAccount.number_changed_by, PayAccount.employee_ref
        ).where(PayAccount.tenant_id == scope.tenant_id, PayAccount.id.in_(ids))
    ).all()
    return {
        i: _said(by == viewer.person_id, who == str(viewer.person_id))
        for i, by, who in rows
    }


def _month(db: Any, scope: Any, ids: Sequence[Any], viewer: Any) -> dict[Any, str]:
    rows = db.execute(
        select(MonthFigures.id, MonthFigures.employee_ref).where(
            MonthFigures.tenant_id == scope.tenant_id, MonthFigures.id.in_(ids)
        )
    ).all()
    return {i: _said(False, who == str(viewer.person_id)) for i, who in rows}


def _checked_by(db: Any, scope: Any, ids: Sequence[Any], viewer: Any) -> dict[Any, str]:
    rows = db.execute(
        select(PayrollRun.id, Party.display_name)
        .join(Party, Party.id == PayrollRun.checked_by_id)
        .where(
            PayrollRun.tenant_id == scope.tenant_id,
            Party.tenant_id == scope.tenant_id,
            PayrollRun.id.in_(ids),
        )
    ).all()
    return dict(rows)


CHECKED_BY = computed("checked_by_name", "Checked by", _checked_by)
RUN = computed("your_part", "Your own", _run)
LOAN = computed("your_part", "Your own", _loan)
ACCOUNT = computed("your_part", "Your own", _account)
MONTH = computed("your_part", "Your own", _month)
