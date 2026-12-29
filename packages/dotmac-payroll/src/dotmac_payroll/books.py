"""What payroll puts in the books, in the same save as what it records: a run
made final, a payslip taken back, and staff loans.

A component or structure names its accounts by their code in the chart. What
belongs to no component is a role; which account each role is, the company says
in the posting rules (``rules.payroll``). With no ledger bound, or an account
missing, nothing is saved. Without accounting the ledger bound keeps the order.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, Final
from uuid import UUID, uuid5

from dotmac_kernel.booking import Entry, LedgerRefusal, Line, bound_ledger
from dotmac_kernel.display import company_day
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_payroll.consequences import build_run_accounting_consequence
from dotmac_payroll.models import (
    PayrollCalculation,
    PayrollCalculationLine,
    PayrollRun,
    PayStructureRevision,
)
from dotmac_payroll.records import Loan, LoanRepayment, Payslip

OWNER: Final = "payroll"
#: All the ledger says of an undoing. What a person typed stays on payroll.
TAKEN_BACK: Final = "payslip reversed"

_KEPT: ContextVar[list[Callable[[], None]] | None] = ContextVar(
    "dotmac_payroll_kept_entries", default=None
)


@contextmanager
def kept_back() -> Iterator[list[Callable[[], None]]]:
    """A command can't write the ledger: its tables are not the command's. What
    would be booked while this holds is kept, in order, and written when the
    caller calls each, after the command and in the same save."""
    kept: list[Callable[[], None]] = []
    token = _KEPT.set(kept)
    try:
        yield kept
    finally:
        _KEPT.reset(token)


def write_kept(kept: list[Callable[[], None]]) -> None:
    """End the keeping and write what was kept. Whatever books after this, such
    as an action's own after-step, is written at once rather than lost."""
    _KEPT.set(None)
    for write in kept:
        write()


def _ledger(write: Callable[[], None]) -> None:
    kept = _KEPT.get()
    if kept is None:
        write()
    else:
        kept.append(write)


def _enter(
    db: Session,
    tenant_id: UUID,
    kind: str,
    document_id: UUID,
    entry: Entry,
    actor: UUID,
) -> None:
    def write() -> None:
        bound_ledger().book(
            db,
            tenant_id=tenant_id,
            owner=OWNER,
            kind=kind,
            document_id=document_id,
            entry=entry,
            actor_id=str(actor),
        )

    _ledger(write)


STAFF_LOANS: Final = "staff_loans"
PAID_FROM: Final = "loan_paid_from"
REPAID_INTO: Final = "loan_repaid_into"
#: A line that names an account by its code; the ledger finds it in its chart.
BY_CODE: Final = "account_code"
INTEREST: Final = "loan_interest"
WRITTEN_OFF: Final = "loan_written_off"
OVERPAID: Final = "overpaid_pay"

_ROLES: Final = (
    (STAFF_LOANS, ("ASSET",), "what staff owe"),
    (PAID_FROM, ("ASSET",), "account loans and pay are paid from by hand"),
    (REPAID_INTO, ("ASSET",), "account money received by hand goes into"),
    (INTEREST, ("REVENUE",), "interest on staff loans"),
    (WRITTEN_OFF, ("EXPENSE",), "loans written off"),
    (
        OVERPAID,
        ("EXPENSE", "LIABILITY", "ASSET"),
        "where pay that was too much is taken out of",
    ),
)


def catalogue_data() -> dict[str, Any]:
    """The roles, in the shape accounting's ``RoleCatalogue.from_data`` reads."""
    return {
        "owner": OWNER,
        "version": "1",
        "roles": [
            {
                "role": role,
                "mapping_keys": [],
                "allowed_classes": list(classes),
                "wildcard_allowed": False,
                "meaning": meaning,
            }
            for role, classes, meaning in _ROLES
        ],
    }


def _by_code(
    code: str, *, debit: Decimal = Decimal(0), credit: Decimal = Decimal(0)
) -> Line:
    return Line(role=BY_CODE, keys=(("code", code),), debit=debit, credit=credit)


def run_final(db: Session, tenant_id: UUID, run_id: UUID, *, actor: UUID) -> None:
    """The run's entry. A run in which nobody earns or costs anything has none."""
    calculations = db.scalars(
        select(PayrollCalculation).where(
            PayrollCalculation.tenant_id == tenant_id,
            PayrollCalculation.run_id == run_id,
        )
    ).all()
    if not any(
        row.gross_amount or row.employer_liability_amount for row in calculations
    ):
        return
    fact = build_run_accounting_consequence(db, tenant_id=tenant_id, run_id=run_id)
    entry = Entry(
        day=fact.posting_date,
        currency=fact.currency_code,
        lines=tuple(
            _by_code(x.account_ref, debit=x.debit, credit=x.credit)
            for x in fact.entries
        ),
    )
    _enter(db, tenant_id, "payroll_run", run_id, entry, actor)


def _lines_of(db: Session, slip: Payslip) -> list[PayrollCalculationLine]:
    return list(
        db.scalars(
            select(PayrollCalculationLine).where(
                PayrollCalculationLine.tenant_id == slip.tenant_id,
                PayrollCalculationLine.calculation_id == slip.calculation_id,
            )
        )
    )


def payslip_taken_back(db: Session, slip: Payslip, *, actor: UUID) -> None:
    """The opposite of that payslip's share of the run's entry."""
    calculation = db.get(PayrollCalculation, slip.calculation_id)
    run = db.get(PayrollRun, calculation.run_id)
    revision = db.get(PayStructureRevision, calculation.revision_id)
    said: list[tuple[str, Decimal, Decimal]] = [
        (revision.net_payable_account_ref, calculation.net_amount, Decimal(0))
    ]
    for line in _lines_of(db, slip):
        if line.component_kind in ("earning", "employer_liability"):
            said.append((line.expense_account_ref, Decimal(0), line.amount))
        if line.component_kind in ("deduction", "employer_liability"):
            said.append((line.liability_account_ref, line.amount, Decimal(0)))
    lines = tuple(
        _by_code(code, debit=debit, credit=credit)
        for code, debit, credit in said
        if debit or credit
    )
    if not lines:
        return
    entry = Entry(
        day=company_day(db, slip.tenant_id, datetime.now(UTC)),
        currency=run.currency_code,
        lines=lines,
    )
    _enter(db, slip.tenant_id, "payslip_reversal", slip.id, entry, actor)


def withheld_on(db: Session, slip: Payslip, amount: Decimal) -> Line:
    """The account the loan line of this payslip was booked to."""
    codes = {
        line.liability_account_ref
        for line in _lines_of(db, slip)
        if line.component_kind == "deduction"
        and line.amount > 0
        and line.evidence_ref.startswith("loans:")
    }
    if len(codes) != 1 or not (code := codes.pop()):
        raise LedgerRefusal("The loan line of the payslip names no one account.")
    return _by_code(code, debit=amount)


def received(amount: Decimal) -> Line:
    """Money taken by hand."""
    return _debit(REPAID_INTO, amount)


def _book(
    db: Session,
    loan: Loan,
    *,
    kind: str,
    document_id: UUID,
    day: date,
    lines: Sequence[Line],
    actor: UUID,
) -> None:
    entry = Entry(
        day=day,
        currency=loan.currency_code,
        lines=tuple(x for x in lines if x.debit or x.credit),
    )
    _enter(db, loan.tenant_id, kind, document_id, entry, actor)


def _debit(role: str, amount: Decimal) -> Line:
    return Line(role=role, debit=amount)


def _credit(role: str, amount: Decimal) -> Line:
    return Line(role=role, credit=amount)


def payout_entry(loan: Loan, *, day: date, from_account: UUID | None) -> Entry:
    """``from_account``: the ledger account of the bank account a file paid
    from. None: paid by hand."""
    paid = (
        _credit(PAID_FROM, loan.principal)
        if from_account is None
        else Line(from_account, credit=loan.principal)
    )
    return Entry(
        day=day,
        currency=loan.currency_code,
        lines=(_debit(STAFF_LOANS, loan.principal), paid),
    )


def paid_out(
    db: Session, loan: Loan, *, day: date, from_account: UUID | None, actor: UUID
) -> None:
    entry = payout_entry(loan, day=day, from_account=from_account)
    _enter(db, loan.tenant_id, "loan_payout", loan.id, entry, actor)


def claimed(db: Session, loan: Loan, *, day: date, actor: UUID) -> None:
    """Pay that was too much is now owed by the person."""
    _book(
        db,
        loan,
        kind="loan_claim",
        document_id=loan.id,
        day=day,
        lines=(
            _debit(STAFF_LOANS, loan.principal),
            _credit(OVERPAID, loan.principal),
        ),
        actor=actor,
    )


def repaid(
    db: Session,
    loan: Loan,
    repayment: LoanRepayment,
    *,
    into: Line,
    day: date,
    actor: UUID,
) -> None:
    """``into``: `withheld_on` a payslip, or `received` by hand."""
    _book(
        db,
        loan,
        kind="loan_repayment",
        document_id=repayment.id,
        day=day,
        lines=(
            into,
            _credit(STAFF_LOANS, repayment.principal),
            _credit(INTEREST, repayment.interest),
        ),
        actor=actor,
    )


def take_back_repayment(
    db: Session, loan: Loan, repayment_id: UUID, *, actor: UUID
) -> None:
    tenant_id, day = loan.tenant_id, company_day(db, loan.tenant_id, datetime.now(UTC))

    def write() -> None:
        bound_ledger().reverse(
            db,
            tenant_id=tenant_id,
            owner=OWNER,
            kind="loan_repayment",
            document_id=repayment_id,
            day=day,
            reason=TAKEN_BACK,
            actor_id=str(actor),
        )

    _ledger(write)


def take_back(
    db: Session, loan: Loan, kind: str, document_id: UUID, *, actor: UUID
) -> None:
    """The opposite of whatever stands under a loan's document, dated today."""
    tenant_id, day = loan.tenant_id, company_day(db, loan.tenant_id, datetime.now(UTC))

    def write() -> None:
        bound_ledger().reverse(
            db,
            tenant_id=tenant_id,
            owner=OWNER,
            kind=kind,
            document_id=document_id,
            day=day,
            reason="taken back: recorded by mistake",
            actor_id=str(actor),
        )

    _ledger(write)


def written_off(
    db: Session, loan: Loan, amount: Decimal, *, day: date, actor: UUID
) -> None:
    _book(
        db,
        loan,
        kind="loan_write_off",
        # A loan can owe again after a write-off and be written off again.
        document_id=uuid5(
            loan.id,
            f"write-off:{loan.written_off}"
            if not loan.write_offs_undone
            else f"write-off:{loan.write_offs_undone}:{loan.written_off}",
        ),
        day=day,
        lines=(_debit(WRITTEN_OFF, amount), _credit(STAFF_LOANS, amount)),
        actor=actor,
    )


def write_off_back(db: Session, loan: Loan, *, day: date, actor: UUID) -> None:
    """All that was written off is owed again: the opposite entry, as its own
    document."""
    _book(
        db,
        loan,
        kind="loan_write_off_back",
        document_id=uuid5(loan.id, f"write-off-back:{loan.write_offs_undone}"),
        day=day,
        lines=(
            _debit(STAFF_LOANS, loan.written_off),
            _credit(WRITTEN_OFF, loan.written_off),
        ),
        actor=actor,
    )


__all__ = ["BY_CODE", "catalogue_data"]
