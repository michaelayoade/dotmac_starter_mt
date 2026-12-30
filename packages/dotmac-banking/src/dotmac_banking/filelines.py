"""The lines of a bank file as data a page-made layout can be written from.

The file is made on the exports page: whoever makes it chooses the layout and all
the waiting lines of one bank file. No bank's layout is named in code.
"""

from __future__ import annotations

from contextvars import ContextVar
from decimal import Decimal
from typing import Any
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.datasets import (
    ColumnType,
    Dataset,
    DatasetPage,
    DatasetQuery,
    FileFeed,
    FileKind,
    SourceColumn,
)
from dotmac_kernel.list_export import ExportRefused
from dotmac_kernel.record_secrets import open_secret_of
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_banking.models import BankFileLine

_CODE = "banking.bank_file_lines"
_MAKE = "banking.bank_file.make"


#: The file being taken by its own road; no other road reads account numbers.
TAKING: ContextVar[UUID | None] = ContextVar("banking_taking", default=None)


def _lines(db: Session, scope: TenantScope, query: DatasetQuery) -> list[Any]:
    """All the waiting lines of one file, never a part and never two files: a
    line already said paid or not paid does not go to the bank again."""
    try:
        ids = {UUID(item) for item in query.ids}
    except ValueError:
        ids = set()
    if not ids:
        raise ExportRefused("choose the lines of one bank file")
    chosen = list(
        db.scalars(
            select(BankFileLine).where(
                BankFileLine.tenant_id == scope.tenant_id, BankFileLine.id.in_(ids)
            )
        )
    )
    files = {line.file_id for line in chosen}
    if len(chosen) != len(ids) or len(files) != 1:
        raise ExportRefused("choose the lines of one bank file")
    if TAKING.get() not in files:
        raise ExportRefused("take the file from its own page")
    waiting = set(
        db.scalars(
            select(BankFileLine.id).where(
                BankFileLine.tenant_id == scope.tenant_id,
                BankFileLine.file_id == files.pop(),
                BankFileLine.status == "waiting",
            )
        )
    )
    if waiting != ids:
        raise ExportRefused("choose every waiting line of the file and no other")
    return sorted(chosen, key=lambda line: line.line_number)


class _Reader:
    def count(self, db: Session, scope: TenantScope, query: DatasetQuery) -> int:
        return len(_lines(db, scope, query))

    def page(self, db: Session, scope: TenantScope, query: DatasetQuery) -> DatasetPage:
        found = _lines(db, scope, query)
        if query.after is not None:
            found = [x for x in found if x.line_number > int(query.after)]
        shown = found[: query.limit]
        rows = []
        for line in shown:
            row = {
                "id": str(line.id),
                "line_number": line.line_number,
                "payee_name": line.payee_name,
                "bank_code": line.bank_code,
                "account_number": open_secret_of(line, "account_secret_sealed"),
                "amount": line.amount,
                "currency": line.currency_code,
                "reference": line.reference,
            }
            rows.append(row)
        more = len(found) > len(shown)
        return DatasetPage(rows, str(shown[-1].line_number) if more else None)


def _column(name: str, label: str, kind: ColumnType = ColumnType.TEXT, **more: Any):
    return SourceColumn(name, type=kind, label=label, **more)


BANK_FILE_LINES = Dataset(
    code=_CODE,
    label="Bank file lines",
    permission=_MAKE,
    export_permission=_MAKE,
    key="id",
    order=("line_number", "id"),
    reader=_Reader(),
    columns=(
        _column("id", "Id"),
        _column("line_number", "Line", ColumnType.INTEGER),
        _column("payee_name", "Paid to"),
        _column("bank_code", "Bank code"),
        _column("account_number", "Account number", private=True),
        _column("amount", "Amount", ColumnType.MONEY),
        _column("currency", "Currency"),
        _column("reference", "Reference"),
    ),
    currencies={"amount": "currency"},
)

_FIELDS = (
    _column("line_number", "Line", ColumnType.INTEGER, example=1),
    _column("payee_name", "Paid to", example="Example Payee"),
    _column("bank_code", "Bank code", example="000"),
    _column("account_number", "Account number", private=True, example="0000000000"),
    _column("amount", "Amount", ColumnType.MONEY, example=Decimal("100.00")),
    _column("currency", "Currency", example="NGN"),
    _column("reference", "Reference", example="PAY-0001"),
)

BANK_PAYMENTS = FileKind(
    "bank_payments",
    _FIELDS,
    exact=("account_number", "amount", "bank_code"),
    currencies={"amount": "currency"},
)

BANK_PAYMENTS_FEED = FileFeed(
    "bank_payments", _CODE, {field.name: field.name for field in _FIELDS}
)

__all__ = ["BANK_FILE_LINES", "BANK_PAYMENTS", "BANK_PAYMENTS_FEED"]
