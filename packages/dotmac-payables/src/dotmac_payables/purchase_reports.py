"""Purchases, credit notes and payments as report data, with the reports
shipped with them. Net purchases are the bills less the credit notes."""

from __future__ import annotations

from typing import Any, Final

import sqlalchemy as sa
from dotmac_kernel.dataset_query import desc, equals, field, query_dataset
from dotmac_kernel.datasets import ColumnType, Dataset
from dotmac_kernel.doctype import Use
from dotmac_kernel.report_declarations import ReportDefinition, ReportShape, Total

from dotmac_payables.models import CreditNote, SupplierInvoice, SupplierPayment
from dotmac_payables.supplier_reports import EXPORT, READ

_SHOWN: Final = Use.LIST | Use.FILE


def _said(
    name: str,
    expression: Any,
    label: str,
    type_: ColumnType | None = None,
    uses: Use = _SHOWN,
):
    return field(name, expression, label, type_, uses=uses, private=False)


def _document(
    code: str,
    label: str,
    model: Any,
    day: Any,
    amounts: tuple[tuple[str, Any, str], ...],
) -> Dataset:
    return query_dataset(
        code=code,
        label=label,
        permission=READ,
        export_permission=EXPORT,
        model=model,
        organisation=model.tenant_id,
        key="id",
        every_reader_sees_all=True,
        period=day,
        fields=(
            field("id", model.id, "Id"),
            _said("day", day, "Day", ColumnType.DATE),
            _said(
                "month",
                sa.func.date(sa.func.date_trunc("month", day)),
                "Month",
                ColumnType.DATE,
            ),
            _said("number", model.number, "Number"),
            _said(
                "supplier",
                model.supplier_name_snapshot,
                "Supplier",
                uses=_SHOWN | Use.FILTER,
            ),
            _said("currency", model.currency_code, "Currency"),
            *(
                _said(name, expression, words, ColumnType.MONEY)
                for name, expression, words in amounts
            ),
            _said("status", model.status, "Status", uses=_SHOWN | Use.FILTER),
        ),
        currencies={name: "currency" for name, _, _ in amounts},
        filters=(equals("status"), equals("supplier")),
        order=(desc("day"),),
    )


def _totals(model: Any) -> tuple[tuple[str, Any, str], ...]:
    return (
        ("net", model.subtotal, "Before tax"),
        ("tax", model.tax_amount, "Tax"),
        ("total", model.total_amount, "Total"),
    )


DATASETS: Final = (
    _document(
        "payables.purchases",
        "Purchases",
        SupplierInvoice,
        SupplierInvoice.invoice_date,
        _totals(SupplierInvoice),
    ),
    _document(
        "payables.credit_book",
        "Supplier credit notes",
        CreditNote,
        CreditNote.credit_date,
        _totals(CreditNote),
    ),
    _document(
        "payables.payment_book",
        "Payments to suppliers",
        SupplierPayment,
        SupplierPayment.value_date,
        (
            ("gross", SupplierPayment.gross_amount, "Owed"),
            ("withheld", SupplierPayment.wht_amount, "Tax withheld"),
            ("net", SupplierPayment.net_amount, "Paid"),
        ),
    ),
)

_APPROVED: Final = {"status": "APPROVED"}


def _book(code: str, label: str, dataset: str, amounts: tuple[str, ...], **more: Any):
    return ReportDefinition(
        code,
        label,
        ReportShape(
            dataset,
            columns=("day", "number", "supplier", "currency", *amounts, "status"),
            **more,
        ),
    )


REPORTS: Final = (
    ReportDefinition(
        "payables.purchases_by_month",
        "Purchases by month",
        ReportShape(
            "payables.purchases",
            filters=_APPROVED,
            group_by=("month",),
            totals=(Total("net"), Total("tax"), Total("total")),
        ),
    ),
    ReportDefinition(
        "payables.purchases_by_supplier",
        "Purchases by supplier",
        ReportShape(
            "payables.purchases",
            filters=_APPROVED,
            group_by=("supplier",),
            totals=(Total("net"), Total("total")),
        ),
    ),
    _book(
        "payables.purchase_day_book",
        "Purchase day book",
        "payables.purchases",
        ("net", "tax", "total"),
        filters=_APPROVED,
    ),
    _book(
        "payables.credit_day_book",
        "Supplier credit note day book",
        "payables.credit_book",
        ("net", "tax", "total"),
        filters=_APPROVED,
    ),
    _book(
        "payables.payment_day_book",
        "Supplier payment day book",
        "payables.payment_book",
        ("gross", "withheld", "net"),
    ),
)
