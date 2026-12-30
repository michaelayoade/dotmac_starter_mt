"""Composed beside payroll and banking: each unpaid part of a posted payslip is
ready to pay, and each approved staff loan waits to be paid out. The bank file
keeps that either is paid once."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import date
from functools import partial
from typing import Any
from uuid import UUID, uuid5

from dotmac_banking import (
    NAME_CHECK,
    PAYMENT_SOURCES,
    NotReadyV1,
    Paid,
    PaidByBankV1,
    PaymentSource,
    ReadyToPayV1,
    claim_by_hand,
    claim_is_noted,
    payment_standing,
    release_by_hand,
)
from dotmac_integration import CheckRefused, checks
from dotmac_kernel.commands import Booking, Command
from dotmac_kernel.contributions import Contribution
from dotmac_kernel.models import Party
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.money import Currency, Money, registered_currency
from dotmac_kernel.record_actions import Act, asked_command
from dotmac_kernel.record_secrets import open_secret_of
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_payroll import books, pay, payment_commands, settlement_books
from dotmac_payroll.models import PayrollCalculation, PayrollLiability, PayrollRun
from dotmac_payroll.ports import (
    ACCOUNT_CHECKS,
    LOAN,
    PAYMENT_GUARDS,
    SALARY,
    AccountChecks,
    PaymentGuard,
)
from dotmac_payroll.records import Loan, PayAccount, PayPart, Payslip

KIND = SALARY
RIGHT = "payroll.run.pay"
LOAN_RIGHT = "payroll.loan.pay"


def _rows(tenant_id: UUID) -> Any:
    return (
        select(PayPart, Payslip, PayrollRun, PayrollLiability)
        .join(PayrollLiability, PayrollLiability.id == PayPart.liability_id)
        .join(
            PayrollCalculation,
            PayrollCalculation.id == PayrollLiability.calculation_id,
        )
        .join(Payslip, Payslip.calculation_id == PayrollCalculation.id)
        .join(PayrollRun, PayrollRun.id == PayrollCalculation.run_id)
        .where(PayPart.tenant_id == tenant_id)
    )


def _waiting(db: Session, tenant_id: UUID) -> list[UUID]:
    found = db.execute(
        _rows(tenant_id).where(
            PayPart.settlement_id.is_(None),
            Payslip.reversed_at.is_(None),
            PayrollRun.status == "finalized",
        )
    )
    return [row[0].id for row in found]


def _read(
    db: Session, tenant_id: UUID, part_id: UUID
) -> ReadyToPayV1 | NotReadyV1 | None:
    row = db.execute(
        _rows(tenant_id)
        .where(PayPart.id == part_id)
        .execution_options(populate_existing=True)
    ).first()
    if row is None:
        return None
    part, slip, run, liability = row
    if slip.reversed_at is not None or run.status != "finalized":
        return NotReadyV1("the payslip is not posted")
    account = db.scalar(
        select(PayAccount).where(
            PayAccount.tenant_id == tenant_id,
            PayAccount.employee_ref == slip.employee_ref,
        )
    )
    if account is None or account.number_secret_sealed is None:
        return NotReadyV1("there is no salary account")
    if account.number_approved_at is None:
        return NotReadyV1("the salary account is not approved")
    changed = account.number_changed_at
    if changed is not None and run.approved_at is not None:
        if changed.replace(tzinfo=None) > run.approved_at.replace(tzinfo=None):
            return NotReadyV1("the account changed after the run was approved")
    return ReadyToPayV1(
        source_kind=KIND,
        source_id=part.id,
        payee_ref=f"employee:{slip.employee_ref}",
        payee_name=account.account_name,
        bank_code=account.bank_code,
        account_row=account,
        account_column="number_secret_sealed",
        check_subject=("payroll.pay_account", str(account.id), "number"),
        amount=Money(
            part.amount, Currency(liability.currency_code, liability.minor_units)
        ),
        reference=f"SAL {run.run_ref}"[:35],
        due_on=run.period_end,
    )


def _paid_together(ctx: Any, done: Sequence[PaidByBankV1]) -> list[tuple[Any, Any]]:
    """One payment and one entry for all the bank confirmed at once; the file
    has its own lines at the bank. The command banking runs with its lines."""
    first = done[0]
    key = f"{first.key.kind}:{first.key.value}"
    return [
        _salaries_call(
            ctx,
            # the same confirmation gives the same payment
            uuid5(first.source_id, key),
            [line.source_id for line in done],
            first.bank_account_id,
            first.day,
            first.reference,
            key,
        )
    ]


def _salaries_call(
    ctx: Any,
    payment_id: UUID,
    part_ids: Sequence[UUID],
    bank_account_id: UUID,
    day: date,
    reference: str,
    key: str,
) -> Paid:
    """The command the bank file runs itself with its lines, with what the
    command leaves for after."""
    command, press = payment_commands.asked(
        ctx, payment_commands.RECORD, "payroll.run.pay"
    )
    value = settlement_books.salaries_value(
        payment_id, part_ids, bank_account_id, day, reference, False, key
    )
    return Paid(command, value, partial(payment_commands.tell, press))


def _paid(ctx: Any, done: PaidByBankV1) -> list[tuple[Any, Any]]:
    return _paid_together(ctx, (done,))


def _loans_waiting(db: Session, tenant_id: UUID) -> list[UUID]:
    """Approved loans not yet paid out. A claim for overpaid money is never one:
    that money left already."""
    return list(
        db.scalars(
            select(Loan.id).where(
                Loan.tenant_id == tenant_id,
                Loan.status == "approved",
                Loan.over_payslip_id.is_(None),
            )
        )
    )


def _loan_read(
    db: Session, tenant_id: UUID, loan_id: UUID
) -> ReadyToPayV1 | NotReadyV1 | None:
    loan = db.scalar(
        select(Loan)
        .where(Loan.tenant_id == tenant_id, Loan.id == loan_id)
        .execution_options(populate_existing=True)
    )
    if loan is None:
        return None
    if loan.status != "approved" or loan.over_payslip_id is not None:
        return NotReadyV1("the loan is not waiting to be paid out")
    account = db.scalar(
        select(PayAccount).where(
            PayAccount.tenant_id == tenant_id,
            PayAccount.employee_ref == loan.employee_ref,
        )
    )
    if account is None or account.number_secret_sealed is None:
        return NotReadyV1("there is no salary account")
    if account.number_approved_at is None:
        return NotReadyV1("the salary account is not approved")
    currency = registered_currency(loan.currency_code)
    if currency is None:
        return NotReadyV1("the currency is not known")
    # not while a payment of it stands: money already sent stays recordable
    if not _standing(db, tenant_id, LOAN, loan.id) and (
        why := pay.why_not_payable(db, tenant_id, loan)
    ):
        return NotReadyV1(why)
    return ReadyToPayV1(
        source_kind=LOAN,
        source_id=loan.id,
        payee_ref=f"employee:{loan.employee_ref}",
        payee_name=account.account_name,
        bank_code=account.bank_code,
        account_row=account,
        account_column="number_secret_sealed",
        check_subject=("payroll.pay_account", str(account.id), "number"),
        amount=Money(loan.principal, currency),
        reference=f"LOAN {str(loan.id)[:8]}",
        due_on=loan.first_day,
    )


def _loan_paid(ctx: Any, done: PaidByBankV1) -> list[tuple[Command, Any]]:
    """The loan's own "pay out", which banking runs with its line in the same
    save, booking the entry from the paying bank account. Banking holds the
    claim already; the loan is locked after it."""
    try:
        paid_from = UUID(done.cash_account_ref or "")
    except ValueError:
        raise pay.Refused(
            "Name the ledger account on the paying bank account first."
        ) from None
    loan = pay._loan(ctx.db, ctx.tenant_id, done.source_id)
    if loan.status != "approved" or not done.reference.strip():
        raise pay.Refused("An approved loan is paid out, with its reference.")
    entry = books.payout_entry(loan, day=done.day, from_account=paid_from)
    # the pay-out's own rule books nothing: the command's booking does
    ctx.db.info.setdefault(pay.BOOKED_BY_BANK, set()).add(loan.id)
    values = {"paid_on": done.day, "reference": done.reference}
    command = replace(
        asked_command(ctx, Loan, "pay_out", loan.id),
        booking=Booking(kind="loan_payout", entry=lambda *_: entry),
    )
    return [(command, Act(loan.id, "", None, values))]


def _standing(db: Session, tenant_id: UUID, kind: str, item: UUID) -> str | None:
    return payment_standing(db, tenant_id, kind, item)


def _claim(ctx: Any, kind: str, item: UUID, reference: str) -> None:
    claim_by_hand(ctx, kind, item, reference)


def _release(ctx: Any, kind: str, item: UUID, reason: str, day: date) -> None:
    release_by_hand(ctx, kind, item, reason, day=day)


def _account_asked(db: Session, tenant_id: UUID, account_id: UUID) -> Any:
    """The account with its number opened for the question, or None."""
    row = db.get(PayAccount, account_id)
    if (
        row is None
        or row.tenant_id != tenant_id
        or row.number_secret_sealed is None
        or not row.bank_code.strip()
    ):
        return None
    number = open_secret_of(row, "number_secret_sealed")
    return (row, number) if number else None


def _subject(account_id: UUID) -> checks.Subject:
    # the same subject a bank file asks about, so one answer serves both
    return checks.Subject("payroll.pay_account", str(account_id), "number")


def _ask_name(db: Session, tenant_id: UUID, account_id: UUID, by: UUID) -> None:
    held = _account_asked(db, tenant_id, account_id)
    if held is None or NAME_CHECK not in checks.providers(db, tenant_id):
        return
    row, number = held
    asked = {
        "tenant_id": tenant_id,
        "capability_id": NAME_CHECK,
        "subject": _subject(account_id),
        "number": number,
        "bank_code": row.bank_code,
    }
    if checks.check_of(db, **asked):
        return
    try:
        person = db.get(Party, UUID(row.employee_ref))
    except ValueError:
        person = None
    try:
        checks.ask(
            db,
            **asked,
            expected_name="" if person is None else person.display_name,
            asked_by=by,
        )
    except CheckRefused as exc:
        raise pay.Refused(str(exc)) from exc


def _name_status(db: Session, tenant_id: UUID, account_id: UUID) -> str:
    held = _account_asked(db, tenant_id, account_id)
    if held is None:
        return "not checked"
    row, number = held
    check = checks.check_of(
        db,
        tenant_id=tenant_id,
        capability_id=NAME_CHECK,
        subject=_subject(account_id),
        number=number,
        bank_code=row.bank_code,
    )
    if check is None:
        return "not checked"
    if check.status == checks.DIFFERS:
        confirmed = ", confirmed" if check.confirmed_at is not None else ""
        return f"in another name{confirmed}"
    return {
        checks.FITS: "fits",
        checks.NOT_FOUND: "unknown to the bank",
        checks.WAITING: "being checked",
    }.get(check.status, "not checked")


module = ModuleManifest(
    code="payroll_bank",
    version="0.1.0",
    dependencies=("payroll", "banking", "integration"),
    contributions=(
        Contribution(ACCOUNT_CHECKS, AccountChecks("bank", _ask_name, _name_status)),
        Contribution(
            PAYMENT_SOURCES,
            PaymentSource(
                source_kind=KIND,
                right=RIGHT,
                private_lines=RIGHT,
                waiting=_waiting,
                read=_read,
                paid=_paid,
                paid_together=_paid_together,
            ),
        ),
        Contribution(
            PAYMENT_SOURCES,
            PaymentSource(
                source_kind=LOAN,
                right=LOAN_RIGHT,
                private_lines=LOAN_RIGHT,
                waiting=_loans_waiting,
                read=_loan_read,
                paid=_loan_paid,
            ),
        ),
        Contribution(
            PAYMENT_GUARDS,
            PaymentGuard(
                code="bank",
                standing=_standing,
                claim=_claim,
                release=_release,
                noted=claim_is_noted,
            ),
        ),
    ),
)

__all__ = ["KIND", "module"]
