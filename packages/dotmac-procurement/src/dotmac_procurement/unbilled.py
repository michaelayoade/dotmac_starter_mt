"""Received but not billed: what came in and no supplier bill holds yet, set
against the account the books keep it on.

The report's values add up to that account. Where the account says something
else than the open deliveries of a supplier, the difference is a row of its own
with what was found. What bills, stock and the books say comes from the modules
that keep them, at ``POINT``; one that is not installed says nothing.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import active_contributions
from dotmac_kernel.datasets import (
    ColumnType,
    Dataset,
    DatasetPage,
    DatasetQuery,
    SourceColumn,
)
from dotmac_kernel.models import Party
from dotmac_kernel.point_calls import say_missing
from dotmac_kernel.report_declarations import ReportDefinition, ReportShape, Total
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_procurement.contracts import ReceiptStatus
from dotmac_procurement.models import (
    GoodsReceipt,
    GoodsReceiptLine,
    PurchaseOrder,
    PurchaseOrderLine,
    SupplierReturn,
    SupplierReturnLine,
)
from dotmac_procurement.ports import stock_item

#: Partners by module code. ``payables``: orders, billed, suppliers_of,
#: price_left. ``inventory``: account, causes. ``accounting``: entries.
POINT: Final = "procurement.receipt_booking"

_CENT = Decimal("0.01")
_ZERO = Decimal(0)


def _cent(value: Decimal) -> Decimal:
    return value.quantize(_CENT, rounding=ROUND_HALF_UP)


def _parts() -> dict[str, Any]:
    return {x.code: x.target for x in active_contributions(POINT)}  # type: ignore[attr-defined]


def _suppliers_of(
    db: Session, tenant_id: UUID, parts: dict[str, Any], ids: Iterable[str]
) -> tuple[dict[str, UUID], set[str]]:
    """Whose each buying document is, by the document's id; and the receipts
    that have an entry, their own or their stock movement's."""
    said = set(ids)
    wanted = []
    for one in said:
        try:
            wanted.append(UUID(one))
        except ValueError:
            continue
    out: dict[str, UUID] = (
        parts["payables"].suppliers_of(db, tenant_id, wanted)
        if "payables" in parts
        else {}
    )
    for key, supplier in db.execute(
        select(GoodsReceipt.id, PurchaseOrder.supplier_party_id)
        .join(PurchaseOrder, PurchaseOrder.id == GoodsReceipt.purchase_order)
        .where(GoodsReceipt.tenant_id == tenant_id, GoodsReceipt.id.in_(wanted))
    ):
        out[str(key)] = supplier
    for key, supplier in db.execute(
        select(SupplierReturn.id, PurchaseOrder.supplier_party_id)
        .join(GoodsReceipt, GoodsReceipt.id == SupplierReturn.receipt)
        .join(PurchaseOrder, PurchaseOrder.id == GoodsReceipt.purchase_order)
        .where(SupplierReturn.tenant_id == tenant_id, SupplierReturn.id.in_(wanted))
    ):
        out[str(key)] = supplier
    booked = set(out)
    # a stock movement belongs to whoever its cause belongs to
    caused = (
        parts["inventory"].causes(db, tenant_id, wanted) if "inventory" in parts else {}
    )
    if caused:
        theirs, _ = _suppliers_of(
            db, tenant_id, parts, (cause for _, cause in caused.values())
        )
        for key, (kind, cause) in caused.items():
            if cause in theirs:
                out[key] = theirs[cause]
                if kind == "goods_receipt":
                    booked.add(cause)
    return out, booked


def _open_deliveries(
    db: Session, tenant_id: UUID, parts: dict[str, Any]
) -> tuple[list[dict[str, Any]], dict[UUID, list[str]], list[UUID]]:
    """Each delivery line bills don't hold, the oldest billed first; per
    supplier the orders billed before the goods came; and their order lines."""
    back = dict(
        db.execute(
            select(
                SupplierReturnLine.receipt_line,
                func.sum(SupplierReturnLine.returned),
            )
            .join(
                SupplierReturn,
                SupplierReturn.id == SupplierReturnLine.supplier_return,
            )
            .where(
                SupplierReturnLine.tenant_id == tenant_id,
                SupplierReturn.status == "sent",
            )
            .group_by(SupplierReturnLine.receipt_line)
        ).all()
    )
    rows = db.execute(
        select(GoodsReceiptLine, GoodsReceipt, PurchaseOrderLine, PurchaseOrder)
        .join(GoodsReceipt, GoodsReceipt.id == GoodsReceiptLine.receipt)
        .join(PurchaseOrderLine, PurchaseOrderLine.id == GoodsReceiptLine.order_line)
        .join(PurchaseOrder, PurchaseOrder.id == PurchaseOrderLine.order_id)
        .where(
            GoodsReceiptLine.tenant_id == tenant_id,
            GoodsReceipt.status == ReceiptStatus.ACCEPTED,
        )
        .order_by(GoodsReceipt.received_on, GoodsReceipt.number)
    ).all()
    # every order with a delivery or a bill, also billed before anything came
    orders = {order.id for *_, order in rows}
    bills = parts.get("payables")
    billed: dict[UUID, Decimal] = {}
    if bills is not None:
        orders.update(bills.orders(db, tenant_id))
        for order_id in orders:
            billed.update(bills.billed(db, tenant_id, order_id))
    out = []
    for line, receipt, ordered, order in rows:
        quantity = (
            Decimal(line.received)
            - Decimal(line.refused or 0)
            - Decimal(back.get(line.id, 0))
        )
        held = min(quantity, billed.get(ordered.id, _ZERO))
        billed[ordered.id] = billed.get(ordered.id, _ZERO) - held
        if quantity - held <= 0:
            continue
        out.append(
            {
                "supplier": order.supplier_party_id,
                "order": order.order_number,
                "receipt_id": str(receipt.id),
                "receipt": receipt.number,
                "since": receipt.received_on,
                "quantity": quantity - held,
                "value": _cent(
                    (quantity - held)
                    * Decimal(ordered.unit_price)
                    * Decimal(receipt.rate or 1)
                ),
                "stocked": ordered.asset_category_id is not None
                or stock_item(ordered) is not None,
            }
        )
    # what is left of a billed quantity came in nowhere yet
    ahead: dict[UUID, list[str]] = {}
    lines = [key for key, left in billed.items() if left > 0]
    for supplier, number in db.execute(
        select(PurchaseOrder.supplier_party_id, PurchaseOrder.order_number)
        .join(PurchaseOrderLine, PurchaseOrderLine.order_id == PurchaseOrder.id)
        .where(PurchaseOrder.tenant_id == tenant_id, PurchaseOrderLine.id.in_(lines))
        .distinct()
        .order_by(PurchaseOrder.order_number)
    ):
        ahead.setdefault(supplier, []).append(number)
    return out, ahead, lines


def _accounts_used(
    db: Session,
    tenant_id: UUID,
    parts: dict[str, Any],
    today: UUID,
    ahead: list[UUID],
) -> list[UUID]:
    """Every account goods were booked on: the one set today, those kept on
    deliveries, and those of bills that came before their goods. An account of
    another type than today's is a cost or a stock account that a bill used
    before stock was in the books: it holds much else and isn't read."""
    used = {today}
    used.update(
        db.scalars(
            select(GoodsReceiptLine.intake_account)
            .where(
                GoodsReceiptLine.tenant_id == tenant_id,
                GoodsReceiptLine.intake_account.is_not(None),
            )
            .distinct()
        )
    )
    goods = [
        line.id
        for line in db.scalars(
            select(PurchaseOrderLine).where(
                PurchaseOrderLine.tenant_id == tenant_id,
                PurchaseOrderLine.id.in_(ahead),
            )
        )
        if line.asset_category_id is not None or stock_item(line)
    ]
    if goods and "payables" in parts:
        used.update(parts["payables"].accounts_of(db, tenant_id, goods))
    if "accounting" in parts:
        used = parts["accounting"].same_type(db, tenant_id, used, today)
    return sorted(used, key=str)


def rows_on(db: Session, tenant_id: UUID, today: date) -> list[dict[str, Any]]:
    """The report's rows: deliveries, then what else the account holds."""
    say_missing(POINT)
    parts = _parts()
    deliveries, ahead, ahead_lines = _open_deliveries(db, tenant_id, parts)
    stock = parts.get("inventory")
    ledger = parts.get("accounting")
    account = None
    if stock is not None and ledger is not None:
        account = stock.account(db, tenant_id)
    entries = []
    if account is not None:
        for one in _accounts_used(db, tenant_id, parts, account, ahead_lines):
            entries += ledger.entries(db, tenant_id, one)
    theirs, booked = _suppliers_of(
        db, tenant_id, parts, [document for document, _, _ in entries]
    )
    names = set(theirs.values()) | {row["supplier"] for row in deliveries}
    said = dict(
        db.execute(
            select(Party.id, Party.display_name).where(
                Party.tenant_id == tenant_id, Party.id.in_(names)
            )
        ).all()
    )
    out: list[dict[str, Any]] = []
    open_value: dict[UUID, Decimal] = {}
    unwritten: dict[UUID, list[str]] = {}
    for row in deliveries:
        supplier = row["supplier"]
        in_books = row["stocked"] and row["receipt_id"] in booked
        cause = ""
        if not in_books:
            cause = "No entry when it came in: booked with the bill"
            if row["stocked"] and account is not None:
                cause = "No entry for this delivery"
                unwritten.setdefault(supplier, []).append(row["receipt"])
        else:
            open_value[supplier] = open_value.get(supplier, _ZERO) + row["value"]
        out.append(
            {
                "supplier": said.get(supplier, ""),
                "order": row["order"],
                "receipt": row["receipt"],
                "since": row["since"],
                "days": Decimal((today - row["since"]).days),
                "quantity": row["quantity"],
                "value": row["value"] if in_books else _ZERO,
                "outside": _ZERO if in_books else row["value"],
                "cause": cause,
            }
        )
    if account is None:
        return out
    balance: dict[UUID, Decimal] = {}
    other: dict[str, Decimal] = {}
    for document, kind, amount in entries:
        if supplier := theirs.get(document):
            balance[supplier] = balance.get(supplier, _ZERO) + amount
        else:
            other[kind] = other.get(kind, _ZERO) + amount
    bills = parts.get("payables")
    left = {} if bills is None else bills.price_left(db, tenant_id)
    for supplier in sorted(set(balance) | set(open_value), key=str):
        difference = balance.get(supplier, _ZERO) - open_value.get(supplier, _ZERO)
        if not difference:
            continue
        found = []
        if orders := ahead.get(supplier):
            found.append(f"billed before the goods came: {', '.join(orders)}")
        if supplier in left:
            found.append(f"price difference not booked: bill {left[supplier]}")
        if receipts := unwritten.get(supplier):
            found.append(f"no entry for delivery: {', '.join(receipts)}")
        cause = "; ".join(found) or "not explained by these documents"
        out.append(_beside(said.get(supplier, ""), difference, cause))
    out.extend(
        _beside("", amount, f"written outside buying: {kind}")
        for kind, amount in sorted(other.items())
        if amount
    )
    return out


def _beside(supplier: str, value: Decimal, cause: str) -> dict[str, Any]:
    return {
        "supplier": supplier,
        "order": "",
        "receipt": "",
        "since": None,
        "days": None,
        "quantity": None,
        "value": value,
        "outside": _ZERO,
        "cause": cause[:400],
    }


class _Unbilled:
    def _all(
        self, db: Session, scope: Any, query: DatasetQuery
    ) -> list[dict[str, Any]]:
        rows = rows_on(db, scope.tenant_id, query.moment.astimezone(query.zone).date())
        return [{"id": f"{number:07d}", **row} for number, row in enumerate(rows)]

    def count(self, db: Session, scope: Any, query: DatasetQuery) -> int:
        return len(self._all(db, scope, query))

    def page(self, db: Session, scope: Any, query: DatasetQuery) -> DatasetPage:
        rows = self._all(db, scope, query)
        if query.after is not None:
            rows = [row for row in rows if row["id"] > query.after]
        shown = rows[: query.limit]
        more = len(rows) > len(shown)
        return DatasetPage(shown, shown[-1]["id"] if more else None)


def _column(name: str, label: str, type_: ColumnType = ColumnType.TEXT) -> SourceColumn:
    return SourceColumn(name, type=type_, label=label)


DATASET: Final = Dataset(
    code="procurement.received_not_billed",
    label="Received but not billed",
    permission="accounting.report.read",
    export_permission="accounting.report.export",
    key="id",
    order=("id",),
    reader=_Unbilled(),
    columns=(
        _column("id", "Id"),
        _column("supplier", "Supplier"),
        _column("order", "Order"),
        _column("receipt", "Delivery"),
        _column("since", "Came in", ColumnType.DATE),
        _column("days", "Days", ColumnType.DECIMAL),
        _column("quantity", "Quantity", ColumnType.DECIMAL),
        _column("value", "On the account", ColumnType.DECIMAL),
        _column("outside", "Not on the account", ColumnType.DECIMAL),
        _column("cause", "Why"),
    ),
)

REPORTS: Final = (
    ReportDefinition(
        "procurement.received_not_billed",
        "Received but not billed",
        ReportShape(
            DATASET.code,
            columns=tuple(x.name for x in DATASET.columns if x.name != "id"),
        ),
    ),
    ReportDefinition(
        "procurement.received_not_billed_by_supplier",
        "Received but not billed, by supplier",
        ReportShape(
            DATASET.code,
            group_by=("supplier",),
            totals=(Total("value"), Total("outside")),
        ),
    ),
)

__all__ = ["DATASET", "POINT", "REPORTS", "rows_on"]
