"""Confirmed payments as data for the report builder and exports."""

from __future__ import annotations

from typing import Any, Final

from dotmac_kernel.dataset_query import QueryFilter, field, query_dataset
from dotmac_kernel.datasets import ColumnType

from dotmac_payments import models

READ: Final = "payments.report.read"
_row: Any = models.PaymentConfirmation

CONFIRMATIONS: Final = query_dataset(
    code="payments.report_confirmations",
    label="Payments confirmed by a provider",
    permission=READ,
    model=_row,
    organisation=_row.tenant_id,
    key="id",
    every_reader_sees_all=True,
    period=_row.observed_at,
    fields=(
        field("id", _row.id, "Id"),
        field("provider", _row.provider_type, "Provider"),
        field("source", _row.source, "Came by"),
        field("observed_at", _row.observed_at, "Seen", ColumnType.DATETIME),
        field("amount", _row.confirmed_amount, "Amount", ColumnType.MONEY),
        field("currency", _row.currency_code, "Currency"),
    ),
    filters=(
        QueryFilter("currency", "equals", ("currency",)),
        QueryFilter("provider", "equals", ("provider",)),
    ),
    currencies={"amount": "currency"},
)

__all__ = ["CONFIRMATIONS", "READ"]
