"""Stock's report data and the reports shipped with it.

Ageing takes what is on hand as the newest of what came in (first in, first
out, by quantity). A transfer in starts a new age at that warehouse.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any, Final

import sqlalchemy as sa
from dotmac_kernel.dataset_query import desc, equals, field, join, query_dataset
from dotmac_kernel.datasets import (
    ColumnType,
    Dataset,
    DatasetPage,
    DatasetQuery,
    SourceColumn,
    SourceFilter,
)
from dotmac_kernel.display import company_zone
from dotmac_kernel.doctype import Use
from dotmac_kernel.report_declarations import ReportDefinition, ReportShape, Total
from sqlalchemy.orm import Session

from dotmac_inventory.free import free_stock
from dotmac_inventory.models import (
    Item,
    Lot,
    StockBalance,
    StockMovement,
    Warehouse,
)

_SHOWN: Final = Use.LIST | Use.FILE


#: What stock is worth gives away what it cost.
_COST: Final = "inventory.cost.read"


def _said(
    name: str,
    expression: Any,
    label: str,
    type_: ColumnType | None = None,
    uses: Use = _SHOWN,
):
    return field(name, expression, label, type_, uses=uses, private=False)


def _names(model: Any) -> tuple[Any, ...]:
    return (
        join(
            Item,
            sa.and_(Item.tenant_id == model.tenant_id, Item.id == model.item_id),
        ),
        join(
            Warehouse,
            sa.and_(
                Warehouse.tenant_id == model.tenant_id,
                Warehouse.id == model.warehouse_id,
            ),
        ),
    )


def _named() -> tuple[Any, ...]:
    return (
        _said("sku", Item.sku, "Item code"),
        _said("item", Item.name, "Item"),
        _said("warehouse", Warehouse.name, "Warehouse", uses=_SHOWN | Use.FILTER),
    )


MOVEMENTS: Final = query_dataset(
    code="inventory.movements",
    label="Stock movements",
    permission="inventory.stock_movement.read",
    model=StockMovement,
    organisation=StockMovement.tenant_id,
    key="id",
    every_reader_sees_all=True,
    joins=_names(StockMovement),
    period=StockMovement.occurred_at,
    fields=(
        field("id", StockMovement.id, "Id"),
        _said("moment", StockMovement.occurred_at, "When", ColumnType.DATETIME),
        # a movement's instant is noon UTC of the day its document says
        _said(
            "day",
            sa.func.date(sa.func.timezone("UTC", StockMovement.occurred_at)),
            "Day",
            ColumnType.DATE,
        ),
        _said(
            "month",
            sa.func.date(
                sa.func.date_trunc(
                    "month", sa.func.timezone("UTC", StockMovement.occurred_at)
                )
            ),
            "Month",
            ColumnType.DATE,
        ),
        _said("movement", StockMovement.kind, "Movement", uses=_SHOWN | Use.FILTER),
        *_named(),
        _said("quantity", StockMovement.quantity_delta, "Quantity", ColumnType.DECIMAL),
        field(
            "value",
            StockMovement.value_delta,
            "Value",
            ColumnType.DECIMAL,
            uses=_SHOWN,
            private=False,
            permission=_COST,
        ),
        _said("currency", StockMovement.currency_code, "Currency"),
    ),
    filters=(equals("warehouse"), equals("movement")),
    order=(desc("day"),),
)


_AGES: Final = (30, 90, 180)
_AGE_NAMES: Final = (*(f"days_{days}" for days in _AGES), "older")


def _aged(held: Decimal, received: Sequence[Decimal]) -> list[Decimal]:
    """``held`` as the newest of what came in: ``received`` is what came in
    within each age, each including the younger ones."""
    out: list[Decimal] = []
    before = Decimal(0)
    for total in received:
        upto = max(min(total, held), before)
        out.append(upto - before)
        before = upto
    out.append(held - before)
    return out


class _Holdings:
    def _all(
        self, db: Session, scope: Any, query: DatasetQuery
    ) -> list[dict[str, Any]]:
        since = [query.moment - timedelta(days=days) for days in _AGES]
        came = (
            sa.select(
                StockMovement.item_id,
                StockMovement.warehouse_id,
                *(
                    sa.func.sum(
                        sa.case(
                            (
                                StockMovement.occurred_at >= moment,
                                StockMovement.quantity_delta,
                            ),
                            else_=0,
                        )
                    ).label(f"upto_{number}")
                    for number, moment in enumerate(since)
                ),
            )
            .where(
                StockMovement.tenant_id == scope.tenant_id,
                StockMovement.quantity_delta > 0,
            )
            .group_by(StockMovement.item_id, StockMovement.warehouse_id)
        )
        received = {
            (row[0], row[1]): [Decimal(x or 0) for x in row[2:]]
            for row in db.execute(came)
        }
        wanted = [StockBalance.tenant_id == scope.tenant_id]
        if warehouse := query.filters.get("warehouse", ""):
            wanted.append(Warehouse.name == warehouse)
        rows = db.execute(
            sa.select(StockBalance, Item.sku, Item.name, Warehouse.name)
            .join(
                Item,
                sa.and_(
                    Item.tenant_id == StockBalance.tenant_id,
                    Item.id == StockBalance.item_id,
                ),
            )
            .join(
                Warehouse,
                sa.and_(
                    Warehouse.tenant_id == StockBalance.tenant_id,
                    Warehouse.id == StockBalance.warehouse_id,
                ),
            )
            .where(*wanted)
            .order_by(Item.sku, Warehouse.name, StockBalance.id)
        ).all()
        nothing = [Decimal(0)] * len(_AGES)
        return [
            {
                "id": f"{number:07d}",
                "sku": sku,
                "item": item,
                "warehouse": store,
                "quantity": balance.quantity_on_hand,
                "value": balance.total_value,
                "free": free_stock(
                    db, scope.tenant_id, balance.item_id, balance.warehouse_id
                ),
                **dict(
                    zip(
                        _AGE_NAMES,
                        _aged(
                            balance.quantity_on_hand,
                            received.get(
                                (balance.item_id, balance.warehouse_id), nothing
                            ),
                        ),
                        strict=True,
                    )
                ),
            }
            for number, (balance, sku, item, store) in enumerate(rows)
        ]

    def count(self, db: Session, scope: Any, query: DatasetQuery) -> int:
        return len(self._all(db, scope, query))

    def page(self, db: Session, scope: Any, query: DatasetQuery) -> DatasetPage:
        rows = self._all(db, scope, query)
        if query.after is not None:
            rows = [row for row in rows if row["id"] > query.after]
        shown = rows[: query.limit]
        more = len(rows) > len(shown)
        return DatasetPage(shown, shown[-1]["id"] if more else None)


def _number(name: str, label: str, permission: str | None = None) -> SourceColumn:
    return SourceColumn(
        name, type=ColumnType.DECIMAL, label=label, permission=permission
    )


class _OnDay:
    """What was held at the end of a day, worked out from the movements, so
    that a past month says what it said."""

    def _all(
        self, db: Session, scope: Any, query: DatasetQuery
    ) -> list[dict[str, Any]]:
        said = query.filters.get("day", "")
        zone = company_zone(db, scope.tenant_id)
        day = date.fromisoformat(said) if said else query.moment.astimezone(zone).date()
        wanted = [
            StockMovement.tenant_id == scope.tenant_id,
            StockMovement.occurred_at
            < datetime.combine(day + timedelta(days=1), time.min, tzinfo=UTC),
        ]
        if warehouse := query.filters.get("warehouse", ""):
            wanted.append(Warehouse.name == warehouse)
        rows = db.execute(
            sa.select(
                Item.sku,
                Item.name,
                Warehouse.name,
                Lot.code,
                sa.func.sum(StockMovement.quantity_delta),
                sa.func.sum(StockMovement.value_delta),
            )
            .join(
                Item,
                sa.and_(
                    Item.tenant_id == StockMovement.tenant_id,
                    Item.id == StockMovement.item_id,
                ),
            )
            .join(
                Warehouse,
                sa.and_(
                    Warehouse.tenant_id == StockMovement.tenant_id,
                    Warehouse.id == StockMovement.warehouse_id,
                ),
            )
            .outerjoin(
                Lot,
                sa.and_(
                    Lot.tenant_id == StockMovement.tenant_id,
                    Lot.id == StockMovement.lot_id,
                ),
            )
            .where(*wanted)
            .group_by(Item.sku, Item.name, Warehouse.name, Lot.code)
            .order_by(Item.sku, Warehouse.name, Lot.code)
        ).all()
        return [
            {
                "id": f"{number:07d}",
                "sku": sku,
                "item": item,
                "warehouse": store,
                "lot": lot or "",
                "quantity": Decimal(quantity or 0),
                "value": Decimal(value or 0),
            }
            for number, (sku, item, store, lot, quantity, value) in enumerate(rows)
            if quantity or value
        ]

    def count(self, db: Session, scope: Any, query: DatasetQuery) -> int:
        return len(self._all(db, scope, query))

    def page(self, db: Session, scope: Any, query: DatasetQuery) -> DatasetPage:
        rows = self._all(db, scope, query)
        if query.after is not None:
            rows = [row for row in rows if row["id"] > query.after]
        shown = rows[: query.limit]
        more = len(rows) > len(shown)
        return DatasetPage(shown, shown[-1]["id"] if more else None)


class _Sheet(_OnDay):
    """What to count, without what should be there."""

    def _all(
        self, db: Session, scope: Any, query: DatasetQuery
    ) -> list[dict[str, Any]]:
        return [
            {
                **{key: row[key] for key in ("id", "sku", "item", "warehouse", "lot")},
                "counted": "",
            }
            for row in super()._all(db, scope, query)
        ]


COUNT_SHEET: Final = Dataset(
    code="inventory.count_sheet",
    label="Count sheet",
    permission="inventory.stock_balance.read",
    key="id",
    order=("id",),
    reader=_Sheet(),
    filters=(SourceFilter("warehouse", reads=()),),
    columns=(
        SourceColumn("id", label="Id"),
        SourceColumn("sku", label="Item code"),
        SourceColumn("item", label="Item"),
        SourceColumn("warehouse", label="Warehouse"),
        SourceColumn("lot", label="Lot"),
        SourceColumn("counted", label="Counted"),
    ),
    holds_no_money=True,
)

HOLDINGS: Final = Dataset(
    code="inventory.holdings",
    label="Stock on hand and its age",
    permission="inventory.stock_balance.read",
    key="id",
    order=("id",),
    reader=_Holdings(),
    filters=(SourceFilter("warehouse", reads=()),),
    columns=(
        SourceColumn("id", label="Id"),
        SourceColumn("sku", label="Item code"),
        SourceColumn("item", label="Item"),
        SourceColumn("warehouse", label="Warehouse"),
        _number("quantity", "On hand"),
        _number("value", "Value", _COST),
        _number("free", "Free"),
        *(_number(f"days_{days}", f"{days} days") for days in _AGES),
        _number("older", "Older"),
    ),
)

ON_DAY: Final = Dataset(
    code="inventory.stock_on_day",
    label="Stock on a day",
    permission="inventory.stock_balance.read",
    key="id",
    order=("id",),
    reader=_OnDay(),
    filters=(
        SourceFilter("day", reads=()),
        SourceFilter("warehouse", reads=()),
    ),
    columns=(
        SourceColumn("id", label="Id"),
        SourceColumn("sku", label="Item code"),
        SourceColumn("item", label="Item"),
        SourceColumn("warehouse", label="Warehouse"),
        SourceColumn("lot", label="Lot"),
        _number("quantity", "On hand"),
        _number("value", "Value", _COST),
    ),
)

DATASETS: Final[tuple[Dataset, ...]] = (MOVEMENTS, HOLDINGS, ON_DAY, COUNT_SHEET)

REPORTS: Final = (
    ReportDefinition(
        "inventory.count_sheet",
        "Count sheet",
        ReportShape(
            "inventory.count_sheet",
            columns=("warehouse", "sku", "item", "lot", "counted"),
        ),
    ),
    ReportDefinition(
        "inventory.value_on_day",
        "Stock value on a day",
        ReportShape(
            "inventory.stock_on_day",
            group_by=("warehouse",),
            totals=(Total("value"),),
        ),
    ),
    ReportDefinition(
        "inventory.valuation",
        "Stock value by warehouse",
        ReportShape(
            "inventory.holdings", group_by=("warehouse",), totals=(Total("value"),)
        ),
    ),
    ReportDefinition(
        "inventory.ageing",
        "Age of stock",
        ReportShape(
            "inventory.holdings",
            group_by=("warehouse",),
            totals=(
                *(Total(f"days_{days}") for days in _AGES),
                Total("older"),
            ),
        ),
    ),
    ReportDefinition(
        "inventory.movements_by_month",
        "Stock movements by month",
        ReportShape(
            "inventory.movements",
            group_by=("month", "movement"),
            totals=(Total("quantity"), Total("value")),
        ),
    ),
    ReportDefinition(
        "inventory.day_book",
        "Stock day book",
        ReportShape(
            "inventory.movements",
            columns=(
                "day",
                "movement",
                "sku",
                "item",
                "warehouse",
                "quantity",
                "value",
            ),
        ),
    ),
)
