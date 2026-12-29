"""What payroll says is still open before a month closes."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.contributions import Partner
from dotmac_kernel.display import company_zone
from dotmac_kernel.models import Party
from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_resolver import SettingSpec, register_specs
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_payroll import service
from dotmac_payroll.models import PayrollCalculation, PayrollLiability, PayrollRun
from dotmac_payroll.pay import (
    AUDIT_OWN_ACCOUNT,
    AUDIT_OWN_LOAN,
    AUDIT_OWN_TAKE_BACK,
)
from dotmac_payroll.records import Loan, PayAccount
from dotmac_payroll.settings import DOMAIN


def _level(key: str, label: str) -> SettingSpec[str]:
    return SettingSpec(
        domain=DOMAIN,
        key=key,
        value_type=SettingValueType.string,
        default="warn",
        label=label,
        description="nothing, warn, or block: the month does not close without it.",
        allowed={"nothing", "warn", "block"},
    )


MONTH_RUNS: Final = _level(
    "month_runs", "A salary run not approved or not posted at month close"
)
MONTH_DEDUCTIONS: Final = _level(
    "month_deductions", "Staff tax and pension not paid at month close"
)
register_specs([MONTH_RUNS, MONTH_DEDUCTIONS])


class _Runs:
    code = "payroll_runs"
    label = "Salary runs not approved or not posted"
    right = "payroll.run.read"
    level = MONTH_RUNS

    def open_in(
        self, db: Session, tenant_id: UUID, first: date, last: date
    ) -> list[tuple[str, str, str]]:
        """Runs of periods up to the month's last day, earlier ones too."""
        runs = db.scalars(
            select(PayrollRun)
            .where(
                PayrollRun.tenant_id == tenant_id,
                PayrollRun.period_end <= last,
                PayrollRun.status.in_(("draft", "approved")),
            )
            .order_by(PayrollRun.period_end, PayrollRun.run_ref)
        )
        return [
            (
                f"{run.run_ref}: "
                + ("not approved" if run.status == "draft" else "not posted"),
                "payroll.payroll_run",
                str(run.id),
            )
            for run in runs
        ]


class _Deductions:
    code = "payroll_deductions"
    label = "Staff tax and pension not paid"
    right = "payroll.statutory.pay"
    level = MONTH_DEDUCTIONS

    def open_in(
        self, db: Session, tenant_id: UUID, first: date, last: date
    ) -> list[tuple[str, str, str]]:
        """One line per account and receiver, never a person's."""
        owed = db.scalars(
            select(PayrollLiability)
            .join(
                PayrollCalculation,
                PayrollCalculation.id == PayrollLiability.calculation_id,
            )
            .join(PayrollRun, PayrollRun.id == PayrollCalculation.run_id)
            .where(
                PayrollLiability.tenant_id == tenant_id,
                PayrollRun.status == "finalized",
                PayrollRun.period_end <= last,
                PayrollLiability.beneficiary_type == "external",
                PayrollLiability.settlement_mode == "external",
            )
        )
        sums: dict[tuple[str, str, str], Decimal] = defaultdict(Decimal)
        for row in owed:
            still = service.effective_liability_amount(row) - row.amount_settled
            if still > 0:
                key = (
                    row.beneficiary_ref,
                    row.liability_account_ref,
                    row.currency_code,
                )
                sums[key] += still
        return [
            (f"{receiver} · {account}: {amount} {currency} not paid", "", "")
            for (receiver, account, currency), amount in sorted(sums.items())
        ]


#: Who may see whose loan it was.
LOAN_READ: Final = "payroll.loan.read"
ACCOUNT_READ: Final = "payroll.pay_account.read"


def own_write_offs(
    db: Session, tenant_id: UUID, first: date, last: date
) -> Sequence[Loan]:
    """Loans written off by their own borrower in these days."""
    return db.scalars(
        select(Loan)
        .where(
            Loan.tenant_id == tenant_id,
            Loan.written_off_on >= first,
            Loan.written_off_on <= last,
            Loan.employee_ref == sa.cast(Loan.written_off_by, sa.String),
        )
        .order_by(Loan.written_off_on, Loan.id)
    ).all()


def own_approvals(
    db: Session, tenant_id: UUID, first: date, last: date
) -> Sequence[Loan]:
    """Loans approved in these days by their own borrower; the history says when."""
    return db.scalars(
        select(Loan)
        .join(
            AuditEvent,
            (AuditEvent.tenant_id == Loan.tenant_id)
            & (AuditEvent.entity_id == sa.cast(Loan.id, sa.String)),
        )
        .where(
            Loan.tenant_id == tenant_id,
            Loan.employee_ref == sa.cast(Loan.approved_by, sa.String),
            AuditEvent.action == AUDIT_OWN_LOAN,
            AuditEvent.occurred_at
            >= datetime.combine(first, time(), company_zone(db, tenant_id)),
            AuditEvent.occurred_at
            < datetime.combine(
                last + timedelta(days=1), time(), company_zone(db, tenant_id)
            ),
        )
        .order_by(AuditEvent.occurred_at, Loan.id)
    ).all()


#: ``did`` for each of the two: the amount of a loan it is about.
_AMOUNTS: Final = {
    "approved": lambda loan: loan.principal,
    "written off": lambda loan: loan.written_off,
    "taken back": lambda loan: loan.principal,
}


def loan_lines(did: str, loans: Sequence[Loan]) -> list[str]:
    """How many and how much, a line per currency; nobody's name."""
    totals: dict[str, list[Decimal]] = defaultdict(list)
    for loan in loans:
        totals[loan.currency_code].append(_AMOUNTS[did](loan))
    return [
        f"{len(amounts)} loan{'s' if len(amounts) > 1 else ''} {did} by the "
        f"borrower themselves: {sum(amounts)} {currency}"
        for currency, amounts in sorted(totals.items())
    ]


def _names(db: Session, tenant_id: UUID, refs: Sequence[str]) -> dict[str, str]:
    return {
        str(party): name
        for party, name in db.execute(
            select(Party.id, Party.display_name).where(
                Party.tenant_id == tenant_id,
                Party.id.in_([UUID(ref) for ref in refs]),
            )
        )
    }


def loan_names(
    db: Session, tenant_id: UUID, did: str, loans: Sequence[Loan]
) -> list[tuple[str, str]]:
    """``(words, loan id)``: for who may read loans."""
    names = _names(db, tenant_id, [loan.employee_ref for loan in loans])
    return [
        (
            f"{names.get(loan.employee_ref, loan.employee_ref)} {did}: "
            f"{_AMOUNTS[did](loan)} {loan.currency_code}",
            str(loan.id),
        )
        for loan in loans
    ]


def _approved_alone(
    db: Session, tenant_id: UUID, first: date, last: date, *, owner: bool
) -> Sequence[PayAccount]:
    """Accounts one person alone approved in these days, each once: their owner,
    or else whoever had changed somebody else's."""
    by = sa.cast(AuditEvent.actor_party_id, sa.String)
    said = sa.exists().where(
        AuditEvent.tenant_id == PayAccount.tenant_id,
        AuditEvent.entity_id == sa.cast(PayAccount.id, sa.String),
        AuditEvent.action == AUDIT_OWN_ACCOUNT,
        AuditEvent.occurred_at
        >= datetime.combine(first, time(), company_zone(db, tenant_id)),
        AuditEvent.occurred_at
        < datetime.combine(
            last + timedelta(days=1), time(), company_zone(db, tenant_id)
        ),
        PayAccount.employee_ref == by if owner else PayAccount.employee_ref != by,
    )
    return db.scalars(
        select(PayAccount)
        .where(PayAccount.tenant_id == tenant_id, said)
        .order_by(PayAccount.id)
    ).all()


def own_accounts(
    db: Session, tenant_id: UUID, first: date, last: date
) -> Sequence[PayAccount]:
    return _approved_alone(db, tenant_id, first, last, owner=True)


def others_accounts(
    db: Session, tenant_id: UUID, first: date, last: date
) -> Sequence[PayAccount]:
    return _approved_alone(db, tenant_id, first, last, owner=False)


def account_lines(
    accounts: Sequence[PayAccount], how: str = "approved by the owner themselves"
) -> list[str]:
    """How many; nobody's name."""
    if not accounts:
        return []
    plural = "s" if len(accounts) > 1 else ""
    return [f"{len(accounts)} pay account{plural} {how}"]


def account_names(
    db: Session,
    tenant_id: UUID,
    accounts: Sequence[PayAccount],
    how: str = "approved their own pay account",
) -> list[tuple[str, str]]:
    """``(words, account id)``: for who may read pay accounts."""
    names = _names(db, tenant_id, [row.employee_ref for row in accounts])
    return [
        (f"{names.get(row.employee_ref, row.employee_ref)} {how}", str(row.id))
        for row in accounts
    ]


#: One person alone: how they are found, counted and named.
ACCOUNT_STEPS: Final = (
    ("own", own_accounts, ()),
    (
        "others",
        others_accounts,
        (
            "changed and approved by the same person",
            "had their account changed and approved by one person",
        ),
    ),
)


def account_report(
    db: Session, tenant_id: UUID, first: date, last: date, *, named: bool
) -> list[tuple[str, str, str]]:
    """``(key, words, account id)``; the id is empty on a line without a name."""
    found: list[tuple[str, str, str]] = []
    for code, find, words in ACCOUNT_STEPS:
        rows = find(db, tenant_id, first, last)
        if named:
            found += [
                (f"{code}:{row}", said, row)
                for said, row in account_names(db, tenant_id, rows, *words[1:])
            ]
        else:
            found += [(code, line, "") for line in account_lines(rows, *words[:1])]
    return found


def own_take_backs(
    db: Session, tenant_id: UUID, first: date, last: date
) -> Sequence[Loan]:
    """Pay-outs and claims taken back in these days by their own borrower or
    maker; the history says so."""
    return db.scalars(
        select(Loan)
        .join(
            AuditEvent,
            (AuditEvent.tenant_id == Loan.tenant_id)
            & (AuditEvent.entity_id == sa.cast(Loan.id, sa.String)),
        )
        .where(
            Loan.tenant_id == tenant_id,
            AuditEvent.action == AUDIT_OWN_TAKE_BACK,
            AuditEvent.occurred_at
            >= datetime.combine(first, time(), company_zone(db, tenant_id)),
            AuditEvent.occurred_at
            < datetime.combine(
                last + timedelta(days=1), time(), company_zone(db, tenant_id)
            ),
        )
        .order_by(AuditEvent.occurred_at, Loan.id)
    ).all()


#: What stands on the list: what was done, and how it is found.
OWN_LOAN_STEPS: Final = (
    ("approved", own_approvals),
    ("written off", own_write_offs),
    ("taken back", own_take_backs),
)


class _OwnLoans:
    """Always on the month's list: how many and how much, no name."""

    code = "payroll_own_loans"
    label = "Loans approved, written off or taken back by their borrower"
    right = "accounting.fiscal_year.read"
    level = None

    def open_in(
        self, db: Session, tenant_id: UUID, first: date, last: date
    ) -> list[tuple[str, str, str]]:
        return [
            (line, "", "")
            for did, find in OWN_LOAN_STEPS
            for line in loan_lines(did, find(db, tenant_id, first, last))
        ]


class _OwnLoanNames:
    code = "payroll_own_loan_names"
    label = "Who did that to their own loan"
    right = LOAN_READ
    level = None
    #: Names never go into what a closed month shows to everybody.
    kept_at_close = False

    def open_in(
        self, db: Session, tenant_id: UUID, first: date, last: date
    ) -> list[tuple[str, str, str]]:
        return [
            (words, "payroll.loan", loan)
            for did, find in OWN_LOAN_STEPS
            for words, loan in loan_names(
                db, tenant_id, did, find(db, tenant_id, first, last)
            )
        ]


class _OwnAccounts:
    """Always on the month's list: how many, no name."""

    code = "payroll_own_accounts"
    label = "Pay accounts approved by one person alone"
    right = "accounting.fiscal_year.read"
    level = None

    def open_in(
        self, db: Session, tenant_id: UUID, first: date, last: date
    ) -> list[tuple[str, str, str]]:
        return [
            (line, "", "")
            for _, line, _ in account_report(db, tenant_id, first, last, named=False)
        ]


class _OwnAccountNames:
    code = "payroll_own_account_names"
    label = "Whose pay account one person approved alone"
    right = ACCOUNT_READ
    level = None
    kept_at_close = False

    def open_in(
        self, db: Session, tenant_id: UUID, first: date, last: date
    ) -> list[tuple[str, str, str]]:
        return [
            (words, "payroll.pay_account", row)
            for _, words, row in account_report(db, tenant_id, first, last, named=True)
        ]


MONTH_ITEMS: Final = (
    Partner(_OwnAccounts.code, _OwnAccounts()),
    Partner(_OwnAccountNames.code, _OwnAccountNames()),
    Partner(_OwnLoans.code, _OwnLoans()),
    Partner(_OwnLoanNames.code, _OwnLoanNames()),
    Partner(_Runs.code, _Runs()),
    Partner(_Deductions.code, _Deductions()),
)

__all__ = [
    "ACCOUNT_READ",
    "account_lines",
    "account_names",
    "account_report",
    "others_accounts",
    "own_accounts",
    "LOAN_READ",
    "MONTH_DEDUCTIONS",
    "MONTH_ITEMS",
    "MONTH_RUNS",
    "OWN_LOAN_STEPS",
    "loan_lines",
    "loan_names",
    "own_approvals",
    "own_write_offs",
]
