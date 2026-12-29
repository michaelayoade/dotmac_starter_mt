"""What payroll asks of others. Each is contributed by a composed module, so
payroll itself knows no staff records, no bank and no ledger."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from sqlalchemy.orm import Session

DAYS_SOURCES: Final = "payroll.days_sources"
PAYMENT_GUARDS: Final = "payroll.payment_guards"
PERSON_NUMBERS: Final = "payroll.person_numbers"
LEAVERS: Final = "payroll.leavers"
PAYSLIP_DOCUMENTS: Final = "payroll.payslip_documents"
#: Whoever keeps the bank accounts: ``options(ctx)``, ``account(db, tenant, id)``
#: -> (ledger account, currency) or None, ``out`` and ``came_in(ctx, account,
#: day, money, ref, words)``, ``held(db, tenant, ref)`` -> why it cannot be
#: withdrawn, or None, ``back(ctx, ref, reason)``. A ref starting
#: "private:<source kind>:" is a private line.
PAYROLL_BANK: Final = "payroll.bank"
FINAL_LEAVE: Final = "payroll.final_leave"
ACCOUNT_CHECKS: Final = "payroll.account_checks"
LEAVE_ENCASHED: Final = "payroll.leave_encashed"


@dataclass(frozen=True, slots=True)
class AccountChecks:
    """Whether the bank knows a salary account and under what name, asked
    through the integrator by whoever is composed with banking."""

    code: str
    #: ``(db, tenant_id, account_id, asked_by)``; does nothing with no
    #: connection, no number or no bank.
    ask: Callable[[Session, UUID, UUID, UUID], None]
    #: ``(db, tenant_id, account_id)`` -> words for the approver.
    status: Callable[[Session, UUID, UUID], str]


@dataclass(frozen=True, slots=True)
class LeaveOwed:
    #: Unused days that are paid on leaving.
    days: Decimal
    #: Days of the month a day's pay is divided by.
    month_days: int
    note: str
    #: Unused days of kinds that are not paid on leaving.
    other_days: Decimal = Decimal(0)


@dataclass(frozen=True, slots=True)
class FinalLeave:
    """Unused leave of somebody who is leaving, from the module that keeps it."""

    code: str
    #: ``(db, tenant_id, employee_ref, first, last, by_calendar_days)``; raises
    #: when the person does not leave in this period or cannot be said.
    owed: Callable[[Session, UUID, str, date, date, bool], LeaveOwed]
    #: ``(db, tenant_id, actor, employee_ref, payslip_id, days)``: paid out;
    #: refuses when the days changed.
    paid: Callable[[Session, UUID, UUID, str, UUID, Decimal], None]
    #: ``(db, tenant_id, actor, employee_ref, payslip_id)``: owed again.
    returned: Callable[[Session, UUID, UUID, str, UUID], None]


@dataclass(frozen=True, slots=True)
class LeaveEncashed:
    """Leave approved to be paid while the person stays, from the module that
    keeps it. Without one, nothing is paid this way."""

    code: str
    #: ``(db, tenant_id, employee_ref, first, last, by_calendar_days)``
    owed: Callable[[Session, UUID, str, date, date, bool], LeaveOwed]
    #: ``(db, tenant_id, actor, employee_ref, payslip_id, days)``: paid; refuses
    #: when the approved days changed.
    paid: Callable[[Session, UUID, UUID, str, UUID, Decimal], None]
    #: ``(db, tenant_id, actor, employee_ref, payslip_id)``: approved again.
    returned: Callable[[Session, UUID, UUID, str, UUID], None]


@dataclass(frozen=True, slots=True)
class PayDays:
    #: Part of the period that is paid, 0 to 1.
    proration: Decimal
    #: Where it comes from, in words.
    note: str
    #: How many days the period counts, on the calendar it was counted by.
    counted: int | None = None


@dataclass(frozen=True, slots=True)
class MonthFacts:
    """One person's days and hours of a period, as they are noted."""

    counted: int
    present: Decimal
    absent: Decimal
    unpaid: Decimal
    hours: Decimal
    #: Why days are unpaid or absent, and what is missing, in words.
    reasons: str
    #: The absent part of the period, on the measure the paid days are counted.
    absent_part: Decimal = Decimal(0)


@dataclass(frozen=True, slots=True)
class DaysSource:
    """Employment and unpaid leave. Raises when it cannot say."""

    code: str
    #: ``(db, tenant_id, employee_ref, first_day, last_day)``
    days: Callable[[Session, UUID, str, date, date], PayDays]
    #: ``(db, tenant_id, employee_ref, first_day, last_day)``: writes nothing.
    month: Callable[[Session, UUID, str, date, date], MonthFacts] | None = None
    #: ``(db, tenant_id, employee_ref, first_day, last_day, since)``: what was
    #: approved since ``since`` that touches those days, each as
    #: ``(kind, id, words)``. Without one, no difference is paid by itself.
    changes: (
        Callable[
            [Session, UUID, str, date, date, datetime],
            tuple[tuple[str, UUID, str], ...],
        ]
        | None
    ) = None


@dataclass(frozen=True, slots=True)
class PaymentGuard:
    """Who keeps that a part is paid once (the bank file)."""

    code: str
    #: ``(db, tenant_id, kind, id)`` -> None when nothing holds it. ``kind`` is
    #: ``SALARY`` (a part of a payslip) or ``LOAN`` (a loan being paid out).
    standing: Callable[[Session, UUID, str, UUID], str | None]
    #: ``(ctx, kind, id, reference)``: paid by hand; refuses when held.
    claim: Callable[[Any, str, UUID, str], None]
    #: ``(ctx, kind, id, reason)``: that payment did not happen after all.
    #: ``(ctx, kind, id, why, day)``: the day is when the money came back.
    release: Callable[[Any, str, UUID, str, date], None]
    #: ``(db, tenant_id, kind, id)``: the bank's note of this money is the
    #: claim's, so what becomes of it is written there and not by payroll.
    noted: Callable[[Session, UUID, str, UUID], bool] | None = None


SALARY: Final = "payroll.salary_part"
LOAN: Final = "payroll.loan"


@dataclass(frozen=True, slots=True)
class PersonNumbers:
    """The numbers a statutory file names, known to the staff records."""

    code: str
    #: ``(db, tenant_id, employee_ref, wanted)`` of tax_number, pension_number,
    #: housing_number, department.
    numbers: Callable[[Session, UUID, str, frozenset[str]], dict[str, str]]
    #: ``(db, tenant_id, employee_refs, wanted)`` -> for whoever lacks one,
    #: ``ref: (record kind, record id, the names lacking)``. Opens nothing.
    missing: (
        Callable[
            [Session, UUID, frozenset[str], frozenset[str]],
            dict[str, tuple[str, str, tuple[str, ...]]],
        ]
        | None
    ) = None
    #: ``(db, tenant_id, employee_refs)`` -> ``ref: (record kind, record id,
    #: ((name, changed at), ...))`` for the numbers ever written. Opens nothing.
    changed: (
        Callable[
            [Session, UUID, frozenset[str]],
            dict[str, tuple[str, str, tuple[tuple[str, datetime], ...]]],
        ]
        | None
    ) = None


@dataclass(frozen=True, slots=True)
class Leavers:
    code: str
    #: ``(db, tenant_id)`` -> employee_ref to last day, of who has left.
    left: Callable[[Session, UUID], dict[str, date]]
    #: ``(db, tenant_id, employee_ref)`` -> their last day once it is set.
    leaving: Callable[[Session, UUID, str], date | None] | None = None
    #: ``(db, tenant_id)`` -> the persons who may be given agreed pay or a
    #: salary account: also who starts later, and who left and is still owed.
    payable: Callable[[Session, UUID], set[UUID]] | None = None


@dataclass(frozen=True, slots=True)
class PayslipDocuments:
    """Who issues a payslip as a document and gives the same one back."""

    code: str
    #: ``(ctx, payslip_id)`` -> ``(filename, pdf bytes)``. Rights are asked by
    #: the caller.
    pdf: Callable[[Any, UUID], tuple[str, bytes]]


#: Payslips that leave by another road than the person's own page.
PAYSLIP_ROADS: Final = "payroll.payslip_roads"


@dataclass(frozen=True)
class PayslipRoad:
    code: str
    #: ``(db, tenant_id, employee_ref, run_id)`` -> where it will go, partly
    #: hidden, or why it did not; empty where this road does not carry it.
    goes_to: Callable[[Session, UUID, str, UUID], str]


__all__ = [
    "PAYSLIP_ROADS",
    "PayslipRoad",
    "DAYS_SOURCES",
    "FINAL_LEAVE",
    "LEAVE_ENCASHED",
    "LeaveEncashed",
    "MonthFacts",
    "FinalLeave",
    "LeaveOwed",
    "LEAVERS",
    "LOAN",
    "PAYROLL_BANK",
    "PAYSLIP_DOCUMENTS",
    "PERSON_NUMBERS",
    "SALARY",
    "Leavers",
    "PayslipDocuments",
    "PersonNumbers",
    "PAYMENT_GUARDS",
    "DaysSource",
    "PayDays",
    "PaymentGuard",
]
