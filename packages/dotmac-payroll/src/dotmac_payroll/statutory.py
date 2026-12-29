"""One row per payslip line of posted runs, as data a page-made layout can be
written from: the file for income tax, pension or any other fund is a layout that
keeps its own component. No authority's layout is named in code.

The person's numbers are opened only when a layout asks for them.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import active_contributions
from dotmac_kernel.datasets import (
    ColumnType,
    Dataset,
    DatasetPage,
    DatasetQuery,
    FileFeed,
    FileKind,
    SourceColumn,
    SourceFilter,
)
from dotmac_kernel.list_export import ExportRefused
from dotmac_kernel.models import Party
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_payroll.models import (
    PayrollCalculation,
    PayrollCalculationLine,
    PayrollRun,
)
from dotmac_payroll.ports import PERSON_NUMBERS
from dotmac_payroll.records import Payslip

_CODE = "payroll.deduction_lines"
READ = "payroll.statutory.read"
NUMBERS = "payroll.statutory.numbers"
_NUMBERS = ("tax_number", "pension_number", "housing_number")
#: What the staff records say about a person, opened only when a file names it.
_OF_THE_PERSON = (*_NUMBERS, "department", "staff_number")


def _rows(scope: TenantScope, query: DatasetQuery) -> Any:
    if query.period_start is None or query.period_end is None:
        raise ExportRefused("choose the days the file is for")
    statement = (
        select(PayrollCalculationLine, PayrollCalculation, Payslip, PayrollRun)
        .join(
            PayrollCalculation,
            PayrollCalculation.id == PayrollCalculationLine.calculation_id,
        )
        .join(PayrollRun, PayrollRun.id == PayrollCalculation.run_id)
        .join(Payslip, Payslip.calculation_id == PayrollCalculation.id)
        .where(
            PayrollCalculationLine.tenant_id == scope.tenant_id,
            PayrollRun.status == "finalized",
            Payslip.reversed_at.is_(None),
            Payslip.period_start >= query.period_start,
            Payslip.period_end <= query.period_end,
        )
        .order_by(PayrollCalculationLine.id)
    )
    if code := query.filters.get("component_code"):
        statement = statement.where(PayrollCalculationLine.component_code == code)
    if query.ids:
        statement = statement.where(
            PayrollCalculationLine.id.in_([UUID(item) for item in query.ids])
        )
    return statement


def _numbers(
    db: Session, tenant_id: UUID, ref: str, wanted: frozenset[str]
) -> dict[str, str]:
    if not wanted:
        return {}
    sources = active_contributions(PERSON_NUMBERS)
    if len(sources) != 1:
        raise ExportRefused("no staff records give the numbers")
    return sources[0].numbers(db, tenant_id, ref, wanted)


class _Reader:
    def count(self, db: Session, scope: TenantScope, query: DatasetQuery) -> int:
        return len(db.execute(_rows(scope, query)).all())

    def page(self, db: Session, scope: TenantScope, query: DatasetQuery) -> DatasetPage:
        statement = _rows(scope, query)
        if query.after is not None:
            statement = statement.where(PayrollCalculationLine.id > UUID(query.after))
        found = db.execute(statement.limit(query.limit + 1)).all()
        shown = found[: query.limit]
        wanted = frozenset(_OF_THE_PERSON) & set(query.columns)
        names: dict[str, str] = {}
        rows = []
        for line, calculation, slip, run in shown:
            ref = calculation.employee_ref
            if ref not in names:
                names[ref] = (
                    db.scalar(
                        select(Party.display_name).where(
                            Party.tenant_id == scope.tenant_id, Party.id == UUID(ref)
                        )
                    )
                    or ""
                )
            rows.append(
                {
                    "id": str(line.id),
                    "person_ref": ref,
                    "person_name": names[ref],
                    "run": run.run_ref,
                    "component_code": line.component_code,
                    "component_name": line.component_name,
                    "component_kind": line.component_kind,
                    "amount": line.amount,
                    "gross": calculation.gross_amount,
                    "currency": calculation.currency_code,
                    "period_start": slip.period_start,
                    "period_end": slip.period_end,
                    **_numbers(db, scope.tenant_id, ref, wanted),
                }
            )
        more = len(found) > len(shown)
        return DatasetPage(rows, str(shown[-1][0].id) if more else None)


def _column(name: str, label: str, kind: ColumnType = ColumnType.TEXT, **more: Any):
    return SourceColumn(name, type=kind, label=label, **more)


def _fields(numbers: str | None) -> tuple[SourceColumn, ...]:
    held: dict[str, Any] = {"private": True}
    if numbers:
        held["permission"] = numbers
    return (
        _column("person_name", "Person", example="Example Person"),
        _column("staff_number", "Staff number", example="E-0001"),
        _column("tax_number", "Tax number", example="0000000000", **held),
        _column("pension_number", "Pension number", example="0000000000", **held),
        _column("housing_number", "Housing fund number", example="000", **held),
        _column("department", "Department", example="Example department"),
        _column("run", "Salary run", example="2000-01"),
        _column("component_code", "Component", example="TAX"),
        _column("component_name", "Component name", example="Income tax"),
        _column("component_kind", "Kind of line", example="deduction"),
        _column("amount", "Amount", ColumnType.MONEY, example=Decimal("100.00")),
        _column("gross", "Gross pay", ColumnType.MONEY, example=Decimal("900.00")),
        _column("currency", "Currency", example="NGN"),
        _column("period_start", "From", ColumnType.DATE, example=date(2000, 1, 1)),
        _column("period_end", "Until", ColumnType.DATE, example=date(2000, 1, 31)),
    )


_MONEY = {"amount": "currency", "gross": "currency"}

DEDUCTION_LINES = Dataset(
    code=_CODE,
    label="Payslip lines for authorities and funds",
    permission=READ,
    export_permission=READ,
    key="id",
    order=("id",),
    reader=_Reader(),
    dated=True,
    filters=(SourceFilter("component_code", reads=(), recorded=True),),
    columns=(
        _column("id", "Id"),
        # two people may have one name: grouped by the person
        _column("person_ref", "Person's own id", example="00000000"),
        *_fields(NUMBERS),
    ),
    currencies=_MONEY,
)

REMITTANCE = FileKind(
    "payroll_remittance",
    _fields(None),
    exact=("amount",),
    currencies=_MONEY,
)

REMITTANCE_FEED = FileFeed(
    "payroll_remittance", _CODE, {item.name: item.name for item in REMITTANCE.fields}
)

__all__ = ["DEDUCTION_LINES", "NUMBERS", "READ", "REMITTANCE", "REMITTANCE_FEED"]
