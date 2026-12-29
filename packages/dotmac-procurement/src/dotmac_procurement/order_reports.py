"""What is ordered and has not come yet, as report data."""

from __future__ import annotations

from typing import Any, Final

import sqlalchemy as sa
from dotmac_kernel.dataset_query import (
    QueryJoin,
    asc,
    equals,
    field,
    query_dataset,
)
from dotmac_kernel.datasets import ColumnType
from dotmac_kernel.doctype import Use
from dotmac_kernel.models import Party
from dotmac_kernel.report_declarations import ReportDefinition, ReportShape, Total

from dotmac_procurement.contracts import PurchaseOrderStatus
from dotmac_procurement.models import PurchaseOrder, PurchaseOrderLine

_SHOWN: Final = Use.LIST | Use.FILE
_ORDER = PurchaseOrder
_LINE = PurchaseOrderLine
_LEFT = _LINE.quantity_ordered - _LINE.quantity_received
#: Approved and not all in: what a supplier still owes.
_OPEN = (PurchaseOrderStatus.APPROVED, PurchaseOrderStatus.PARTIALLY_RECEIVED)


def _said(
    name: str,
    expression: Any,
    label: str,
    type_: ColumnType | None = None,
    uses: Use = _SHOWN,
):
    return field(name, expression, label, type_, uses=uses, private=False)


DATASETS: Final = (
    query_dataset(
        code="procurement.on_order",
        label="Goods still to come",
        permission="procurement.purchase_order.read",
        export_permission="procurement.purchase_order.export",
        model=_LINE,
        organisation=_LINE.tenant_id,
        key="id",
        every_reader_sees_all=True,
        joins=(
            QueryJoin(
                _ORDER,
                sa.and_(
                    _ORDER.tenant_id == _LINE.tenant_id,
                    _ORDER.id == _LINE.order_id,
                    _ORDER.status.in_(_OPEN),
                    _LEFT > 0,
                ),
            ),
            QueryJoin(
                Party,
                sa.and_(
                    Party.tenant_id == _ORDER.tenant_id,
                    Party.id == _ORDER.supplier_party_id,
                ),
            ),
        ),
        period=_ORDER.ordered_on,
        fields=(
            field("id", _LINE.id, "Id"),
            _said(
                "expected",
                _ORDER.expected_delivery_date,
                "Expected on",
                ColumnType.DATE,
            ),
            _said("number", _ORDER.order_number, "Order"),
            _said("supplier", Party.display_name, "Supplier", uses=_SHOWN | Use.FILTER),
            _said("description", _LINE.description, "What"),
            _said("ordered", _LINE.quantity_ordered, "Ordered", ColumnType.DECIMAL),
            _said("received", _LINE.quantity_received, "Received", ColumnType.DECIMAL),
            _said("left", _LEFT, "Still to come", ColumnType.DECIMAL),
            _said("unit", _LINE.unit, "Unit"),
            _said("currency", _ORDER.currency_code, "Currency"),
            _said("price", _LINE.unit_price, "Unit price", ColumnType.MONEY),
            _said("value", _LEFT * _LINE.unit_price, "Value", ColumnType.MONEY),
        ),
        currencies={"price": "currency", "value": "currency"},
        filters=(equals("supplier"),),
        order=(asc("expected"),),
    ),
)

REPORTS: Final = (
    ReportDefinition(
        "procurement.goods_to_come",
        "Goods still to come",
        ReportShape(
            "procurement.on_order",
            columns=(
                "expected",
                "number",
                "supplier",
                "description",
                "left",
                "unit",
                "currency",
                "value",
            ),
        ),
    ),
    ReportDefinition(
        "procurement.on_order_by_supplier",
        "On order by supplier",
        ReportShape(
            "procurement.on_order",
            group_by=("supplier", "currency"),
            totals=(Total("value"),),
        ),
    ),
)
