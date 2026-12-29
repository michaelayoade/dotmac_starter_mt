"""The ledger accounts payroll books on (``accounting.held_accounts``). Payroll
names them by their chart code."""

from __future__ import annotations

from datetime import UTC, date, datetime
from uuid import UUID

from dotmac_kernel.display import company_day
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_payroll.models import (
    EmployeePayAssignment,
    PayComponent,
    PayrollCalculation,
    PayrollCalculationLine,
    PayrollLiability,
    PayrollRun,
    PayStructure,
    PayStructureRevision,
    PayStructureRule,
)
from dotmac_payroll.records import Payslip

_OPEN_RUNS = ("draft", "approved")
_LEFT_UNPAID = " (somebody who left is not yet paid)"


def held(db: Session, tenant_id: UUID) -> dict[str, tuple[str, bool]]:
    """Active pay components, the pay structure versions still in use and what
    is still to be paid. Retired components and replaced versions are history:
    nobody can change them, so they hold nothing."""
    out: dict[str, tuple[str, bool]] = {}

    def hold(code: object, who: str) -> None:
        ref = str(code or "").strip()
        if ref:
            out[ref] = (who, True)

    components = db.execute(
        select(
            PayComponent.component_code,
            PayComponent.expense_account_ref,
            PayComponent.liability_account_ref,
        ).where(PayComponent.tenant_id == tenant_id, PayComponent.status == "active")
    )
    for code, expense, liability in components:
        for account in (expense, liability):
            hold(account, f"the pay component {code}")

    in_use = _revisions_in_use(db, tenant_id)
    waiting = _waiting_for_pay(db, tenant_id)

    def who(revision_id: UUID, plain: str) -> str:
        return plain + (_LEFT_UNPAID if revision_id in waiting else "")

    for revision_id, net in db.execute(
        select(
            PayStructureRevision.id, PayStructureRevision.net_payable_account_ref
        ).where(
            PayStructureRevision.tenant_id == tenant_id,
            PayStructureRevision.id.in_(in_use),
        )
    ):
        hold(net, who(revision_id, "a pay structure's net pay"))
    rules = db.execute(
        select(
            PayStructureRule.revision_id,
            PayStructureRule.expense_account_ref,
            PayStructureRule.liability_account_ref,
        ).where(
            PayStructureRule.tenant_id == tenant_id,
            PayStructureRule.revision_id.in_(in_use),
        )
    )
    for revision_id, expense, liability in rules:
        for account in (expense, liability):
            hold(account, who(revision_id, "a pay structure"))

    lines = db.execute(
        select(
            PayrollCalculationLine.expense_account_ref,
            PayrollCalculationLine.liability_account_ref,
        )
        .join(
            PayrollCalculation,
            (PayrollCalculation.tenant_id == PayrollCalculationLine.tenant_id)
            & (PayrollCalculation.id == PayrollCalculationLine.calculation_id),
        )
        .join(
            PayrollRun,
            (PayrollRun.tenant_id == PayrollCalculation.tenant_id)
            & (PayrollRun.id == PayrollCalculation.run_id),
        )
        .where(
            PayrollCalculationLine.tenant_id == tenant_id,
            PayrollRun.status.in_(_OPEN_RUNS),
        )
    )
    for expense, liability in lines:
        for account in (expense, liability):
            hold(account, "a pay run not yet final")

    for account in db.scalars(
        select(PayrollLiability.liability_account_ref).where(
            PayrollLiability.tenant_id == tenant_id,
            PayrollLiability.status != "settled",
        )
    ):
        hold(account, "pay still to be paid out")
    return out


def _still_on(
    db: Session, tenant_id: UUID, today: date
) -> list[tuple[UUID, str, date | None]]:
    """(version, person, last day) of the assignments that still keep a version:
    running, or ended in a time the person is yet to be paid for. A payslip that
    was taken back is no pay. Somebody never paid is let go once a final run of
    their last day lists them as left out, or where they ended before the
    company's first final run."""
    final = (PayrollRun.tenant_id == tenant_id, PayrollRun.status == "finalized")
    taken_back = (
        select(Payslip.id)
        .where(
            Payslip.tenant_id == tenant_id,
            Payslip.calculation_id == PayrollCalculation.id,
            Payslip.reversed_at.is_not(None),
        )
        .exists()
    )
    paid = dict(
        db.execute(
            select(PayrollCalculation.employee_ref, func.max(PayrollRun.period_end))
            .join(
                PayrollRun,
                (PayrollRun.tenant_id == PayrollCalculation.tenant_id)
                & (PayrollRun.id == PayrollCalculation.run_id),
            )
            .where(*final, ~taken_back)
            .group_by(PayrollCalculation.employee_ref)
        ).all()
    )
    runs = db.execute(
        select(
            PayrollRun.period_start, PayrollRun.period_end, PayrollRun.left_out
        ).where(*final)
    ).all()
    first = min((start for start, _, _ in runs), default=None)
    slips = db.execute(
        select(
            Payslip.employee_ref,
            Payslip.period_start,
            Payslip.period_end,
            Payslip.reversed_at,
        )
        .join(PayrollCalculation, PayrollCalculation.id == Payslip.calculation_id)
        .join(PayrollRun, PayrollRun.id == PayrollCalculation.run_id)
        # a cancelled run's payslips pay nobody
        .where(Payslip.tenant_id == tenant_id, PayrollRun.status != "cancelled")
    ).all()
    standing = {
        (person, start, end) for person, start, end, gone in slips if gone is None
    }
    #: Taken back and not made again: to be paid again, whatever came later.
    again: dict[str, list[tuple[date, date]]] = {}
    for person, start, end, gone in slips:
        if gone is not None and (person, start, end) not in standing:
            again.setdefault(person, []).append((start, end))

    def keeps(person: str, since: date, until: date | None) -> bool:
        if until is None or until >= today:
            return True
        if any(start <= until and end >= since for start, end in again.get(person, ())):
            return True
        if person in paid:
            return until > paid[person]
        if first is not None and until < first:
            return False
        return not any(
            start <= until <= end and person in {ref for ref, _ in left or ()}
            for start, end, left in runs
        )

    assignment = EmployeePayAssignment
    return [
        (revision_id, person, until)
        for revision_id, person, since, until in db.execute(
            select(
                assignment.revision_id,
                assignment.employee_ref,
                assignment.effective_from,
                assignment.effective_to,
            ).where(assignment.tenant_id == tenant_id, assignment.status == "active")
        )
        if keeps(person, since, until)
    ]


def _waiting_for_pay(db: Session, tenant_id: UUID) -> set[UUID]:
    """Versions held for somebody who has left and is not yet paid. The refusal
    is read by whoever may move an account: it says neither who nor when."""
    today = company_day(db, tenant_id, datetime.now(UTC))
    return {
        revision_id
        for revision_id, _person, until in _still_on(db, tenant_id, today)
        if until is not None and until < today
    }


def _revisions_in_use(db: Session, tenant_id: UUID) -> set[UUID]:
    """An active structure's newest version, a version somebody is still on or
    was on in a time no final run has paid that person for, and a version a run
    not yet final was worked out with."""
    today = company_day(db, tenant_id, datetime.now(UTC))
    revision = PayStructureRevision
    newest = (
        select(revision.structure_id, func.max(revision.version).label("version"))
        .where(revision.tenant_id == tenant_id)
        .group_by(revision.structure_id)
        .subquery()
    )
    found = set(
        db.scalars(
            select(revision.id)
            .join(
                newest,
                (newest.c.structure_id == revision.structure_id)
                & (newest.c.version == revision.version),
            )
            .join(
                PayStructure,
                (PayStructure.tenant_id == revision.tenant_id)
                & (PayStructure.id == revision.structure_id),
            )
            .where(revision.tenant_id == tenant_id, PayStructure.status == "active")
        )
    )
    for revision_id, _, _ in _still_on(db, tenant_id, today):
        found.add(revision_id)
    found.update(
        db.scalars(
            select(PayrollCalculation.revision_id)
            .join(
                PayrollRun,
                (PayrollRun.tenant_id == PayrollCalculation.tenant_id)
                & (PayrollRun.id == PayrollCalculation.run_id),
            )
            .where(
                PayrollCalculation.tenant_id == tenant_id,
                PayrollRun.status.in_(_OPEN_RUNS),
            )
        )
    )
    return found
