"""Who is still to be paid, one row per unpaid part of a posted payslip: what
somebody paying by hand works from. The list on screen and its exports show a
number partly hidden. The full numbers are in one file, taken on the run by
whoever may show salary account numbers; taking it is kept in the history.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.datasets import (
    ColumnType,
    Dataset,
    DatasetPage,
    DatasetQuery,
    SourceColumn,
)
from dotmac_kernel.exceptions import ConflictError, ForbiddenError
from dotmac_kernel.list_export import write_csv
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Party
from dotmac_kernel.record_actions import GivenFile
from dotmac_kernel.record_secrets import open_secret_of
from dotmac_kernel.report_declarations import ReportDefinition, ReportShape
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_payroll import pay
from dotmac_payroll.models import (
    PayrollCalculation,
    PayrollLiability,
    PayrollRun,
)
from dotmac_payroll.ports import SALARY
from dotmac_payroll.records import PayAccount, PayPart, Payslip

_CODE = "payroll.payment_list"
RIGHT = "payroll.run.pay"
NUMBERS = "payroll.pay_account.show"


def _rows(scope: TenantScope, query: DatasetQuery) -> Any:
    statement = (
        select(PayPart, Payslip, PayrollRun, PayrollLiability)
        .join(PayrollLiability, PayrollLiability.id == PayPart.liability_id)
        .join(
            PayrollCalculation,
            PayrollCalculation.id == PayrollLiability.calculation_id,
        )
        .join(Payslip, Payslip.calculation_id == PayrollCalculation.id)
        .join(PayrollRun, PayrollRun.id == PayrollCalculation.run_id)
        .where(
            PayPart.tenant_id == scope.tenant_id,
            PayPart.settlement_id.is_(None),
            Payslip.reversed_at.is_(None),
            PayrollRun.status == "finalized",
        )
        .order_by(PayPart.id)
    )
    if query.ids:
        statement = statement.where(PayPart.id.in_([UUID(item) for item in query.ids]))
    return statement


def _covered(number: str) -> str:
    """The last four, and only of a number long enough to stay hidden."""
    return f"****{number[-4:]}" if len(number) >= 8 else "****" if number else ""


def _usable(account: Any, run: Any) -> str:
    """Why this number may not be paid to; "" when it may. The bank file asks
    the same."""
    if account is None or account.number_secret_sealed is None:
        return "no salary account"
    if account.number_approved_at is None:
        return "account not approved"
    changed = account.number_changed_at
    if changed is not None and run.approved_at is not None:
        if changed.replace(tzinfo=None) > run.approved_at.replace(tzinfo=None):
            return "account changed after the run was approved"
    return ""


def _row(
    db: Session,
    tenant_id: UUID,
    part: Any,
    slip: Any,
    run: Any,
    liability: Any,
) -> tuple[dict[str, Any], str]:
    """The row, and the full number when it may be paid to, else ""."""
    account = db.scalar(
        select(PayAccount).where(
            PayAccount.tenant_id == tenant_id,
            PayAccount.employee_ref == slip.employee_ref,
        )
    )
    name = db.scalar(
        select(Party.display_name).where(
            Party.tenant_id == tenant_id, Party.id == UUID(slip.employee_ref)
        )
    )
    # P2: a part a bank file holds is not to be paid again from this list
    guard = pay._guard()
    held = None if guard is None else guard.standing(db, tenant_id, SALARY, part.id)
    why = _usable(account, run) if held is None else f"already {held}"
    number = ""
    if account is not None:
        number = open_secret_of(account, "number_secret_sealed") or ""
    row = {
        "id": str(part.id),
        "person_name": name or "",
        "run": run.run_ref,
        "due_on": run.period_end,
        "account_name": account.account_name if account else "",
        "bank_code": account.bank_code if account else "",
        "account_covered": _covered(number),
        "account_note": why,
        "amount": part.amount,
        "currency": liability.currency_code,
    }
    return row, "" if why else number


class _Reader:
    def count(self, db: Session, scope: TenantScope, query: DatasetQuery) -> int:
        return len(db.execute(_rows(scope, query)).all())

    def page(self, db: Session, scope: TenantScope, query: DatasetQuery) -> DatasetPage:
        statement = _rows(scope, query)
        if query.after is not None:
            statement = statement.where(PayPart.id > UUID(query.after))
        found = db.execute(statement.limit(query.limit + 1)).all()
        shown = found[: query.limit]
        rows = [_row(db, scope.tenant_id, *each)[0] for each in shown]
        more = len(found) > len(shown)
        return DatasetPage(rows, str(shown[-1][0].id) if more else None)


def _column(name: str, label: str, kind: ColumnType = ColumnType.TEXT, **more: Any):
    return SourceColumn(name, type=kind, label=label, **more)


_HELD: dict[str, Any] = {"private": True}
_COLUMNS = (
    _column("person_name", "Person", example="Example Person", **_HELD),
    _column("run", "Salary run", example="2000-01"),
    _column("due_on", "Due", ColumnType.DATE, example=date(2000, 1, 31)),
    _column("account_name", "Account name", example="Example Person", **_HELD),
    _column("bank_code", "Bank", example="000", **_HELD),
    _column("account_covered", "Account number", example="****0000", **_HELD),
    _column("account_note", "Not to be paid to", example="account not approved"),
    _column("amount", "Amount", ColumnType.MONEY, example=Decimal("100.00"), **_HELD),
    _column("currency", "Currency", example="NGN"),
)

PAYMENT_LIST = Dataset(
    code=_CODE,
    label="Pay still to be paid",
    permission=RIGHT,
    export_permission=RIGHT,
    key="id",
    order=("id",),
    reader=_Reader(),
    columns=(_column("id", "Id"), *_COLUMNS),
    currencies={"amount": "currency"},
)

REPORT = ReportDefinition(
    _CODE,
    "Payment list",
    ReportShape(_CODE, columns=tuple(item.name for item in _COLUMNS)),
)


def run_file(ctx: ListContext, run_id: UUID, values: Mapping[str, Any]) -> GivenFile:
    """The run's unpaid pay with full account numbers. A number that may not be
    paid to is left out, with the reason."""
    if not (ctx.can(RIGHT) and ctx.can(NUMBERS)):
        raise ForbiddenError("You do not have the right to pay and see numbers.")
    # claimed parts are left out row by row; unreadable claims refuse it all
    if pay._guard() is None and pay.bank_left_out(ctx.db):
        raise ConflictError(
            "Banking can't be read: a bank file may be out.", code="blocked"
        )
    if pay._guard() is None and pay.bank_is_off():
        raise ConflictError(
            "Switch Banking on to pay: a bank file may be out.", code="blocked"
        )
    scope = TenantScope(ctx.tenant_id)
    statement = _rows(scope, DatasetQuery(None, (), {}, None, 0)).where(
        PayrollRun.id == run_id
    )
    rows = []
    for each in ctx.db.execute(statement).all():
        row, number = _row(ctx.db, ctx.tenant_id, *each)
        rows.append({**row, "account_number": number})
    keys = tuple(
        "account_number" if item.name == "account_covered" else item.name
        for item in _COLUMNS
    )
    body = write_csv([item.label for item in _COLUMNS], keys, rows)
    return GivenFile("payment-list.csv", "text/csv", body)


__all__ = ["PAYMENT_LIST", "REPORT", "run_file"]
