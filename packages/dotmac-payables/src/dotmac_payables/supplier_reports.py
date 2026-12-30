"""What is owed to each supplier: balance, ageing and statement.

The statement and the balance are the liability events, the one signed record of
every change to what is owed. Ageing is the open obligations by their due day.
Advances are money already paid and stand beside them.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from datetime import UTC, date, datetime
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
    SourceFilter,
)
from dotmac_kernel.display import company_day
from dotmac_kernel.models import Party
from dotmac_kernel.money import DEFAULT_ROUNDING
from dotmac_kernel.page_types import Report, nav_item, page_slot
from dotmac_kernel.web_surfaces import LocalizedText, WebSurfaceContribution
from fastapi import APIRouter
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from dotmac_payables.contracts import CreditNoteStatus, InvoiceStatus
from dotmac_payables.match import bound_goods, bound_project_lines
from dotmac_payables.models import (
    CreditNote,
    LiabilityEvent,
    PaymentObligation,
    SupplierInvoice,
    SupplierPayment,
)
from dotmac_payables.records import (
    AdvanceStatus,
    BillStatus,
    CreditStatus,
    SupplierAdvance,
    SupplierBill,
    SupplierBillLine,
    SupplierCredit,
    SupplierCreditLine,
    SupplierTerms,
)

READ = "payables.report.read"
EXPORT = "payables.report.export"

#: Ageing columns and the most days overdue each holds.
_BUCKETS = (("not_due", 0), ("days_30", 30), ("days_60", 60), ("days_90", 90))
_OVER = "older"
_AGEING = (*(name for name, _ in _BUCKETS), _OVER)


def _bucket(days: int) -> str:
    return next((name for name, most in _BUCKETS if days <= most), _OVER)


def _names(db: Session, tenant_id: UUID, refs: Iterable[str]) -> dict[str, str]:
    ids = {}
    for ref in refs:
        try:
            ids[UUID(ref)] = ref
        except ValueError:
            continue
    found = db.execute(
        select(Party.id, Party.display_name).where(
            Party.tenant_id == tenant_id, Party.id.in_(ids)
        )
    ).all()
    return {ids[party]: name for party, name in found}


def ageing(
    db: Session, tenant_id: UUID, today: date, supplier: str = ""
) -> dict[tuple[str, str], dict[str, Decimal]]:
    """By supplier and currency: what is open in each age, unused credit and
    advances, and ``net``, what is left to pay after those two."""
    out: dict[tuple[str, str], dict[str, Decimal]] = defaultdict(
        lambda: defaultdict(Decimal)
    )
    owed = (
        select(
            SupplierInvoice.supplier_ref,
            PaymentObligation.currency_code,
            PaymentObligation.due_date,
            PaymentObligation.outstanding_amount,
        )
        .join(SupplierInvoice, SupplierInvoice.id == PaymentObligation.invoice_id)
        .where(
            PaymentObligation.tenant_id == tenant_id,
            SupplierInvoice.tenant_id == tenant_id,
            SupplierInvoice.status == InvoiceStatus.APPROVED,
            SupplierInvoice.reversed_at.is_(None),
            PaymentObligation.outstanding_amount > 0,
        )
    )
    credit = select(
        CreditNote.supplier_ref, CreditNote.currency_code, CreditNote.available_amount
    ).where(
        CreditNote.tenant_id == tenant_id,
        CreditNote.status == CreditNoteStatus.APPROVED,
        CreditNote.available_amount > 0,
    )
    advances = select(
        SupplierAdvance.supplier,
        SupplierAdvance.currency_code,
        SupplierAdvance.paid,
        SupplierAdvance.used,
        SupplierAdvance.refunded,
    ).where(
        SupplierAdvance.tenant_id == tenant_id,
        SupplierAdvance.status == AdvanceStatus.PAID,
    )
    if supplier:
        owed = owed.where(SupplierInvoice.supplier_ref == supplier)
        credit = credit.where(CreditNote.supplier_ref == supplier)
        advances = advances.where(SupplierAdvance.supplier == UUID(supplier))
    for ref, unit, due, amount in db.execute(owed):
        row = out[(ref, unit)]
        row[_bucket(max((today - due).days, 0))] += amount
        row["net"] += amount
    for ref, unit, amount in db.execute(credit):
        out[(ref, unit)]["credit"] += amount
        out[(ref, unit)]["net"] -= amount
    for party, unit, paid, used, back in db.execute(advances):
        left = paid - (used or Decimal(0)) - (back or Decimal(0))
        if left > 0:
            out[(str(party), unit)]["advance"] += left
            out[(str(party), unit)]["net"] -= left
    return out


def _party_of(db: Session, tenant_id: UUID, value: str) -> str:
    """A filter names a supplier by its party or by its supplier record."""
    try:
        record = db.get(SupplierTerms, UUID(value))
    except ValueError:
        return value
    if record is not None and record.tenant_id == tenant_id:
        return str(record.supplier)
    return value


def _page(rows: list[dict[str, object]], query: DatasetQuery) -> DatasetPage:
    if query.after is not None:
        rows = [row for row in rows if str(row["id"]) > query.after]
    shown = rows[: query.limit]
    more = len(rows) > len(shown)
    return DatasetPage(shown, str(shown[-1]["id"]) if more else None)


class _Rows:
    def _all(
        self, db: Session, scope: TenantScope, query: DatasetQuery
    ) -> list[dict[str, object]]:
        raise NotImplementedError

    def count(self, db: Session, scope: TenantScope, query: DatasetQuery) -> int:
        return len(self._all(db, scope, query))

    def page(self, db: Session, scope: TenantScope, query: DatasetQuery) -> DatasetPage:
        return _page(self._all(db, scope, query), query)


class _Ageing(_Rows):
    def _all(
        self, db: Session, scope: TenantScope, query: DatasetQuery
    ) -> list[dict[str, object]]:
        tenant_id = scope.tenant_id
        supplier = query.filters.get("supplier", "")
        if supplier:
            supplier = _party_of(db, tenant_id, supplier)
        today = company_day(db, tenant_id, query.moment)
        found = ageing(db, tenant_id, today, supplier)
        names = _names(db, tenant_id, [ref for ref, _ in found])
        ordered = sorted(found, key=lambda x: (names.get(x[0], x[0]), x))
        return [
            {
                "id": f"{number:07d}",
                "supplier": names.get(ref, ref),
                **{
                    name: found[(ref, unit)].get(name, Decimal(0))
                    for name in (*_AGEING, "credit", "advance", "net")
                },
                "currency": unit,
            }
            for number, (ref, unit) in enumerate(ordered)
        ]


_EVENT_WORDS = {
    "historical_settlement": "Paid before",
    "credit_reversed": "Credit reversed",
    "credit_refunded": "Refund received",
    "credit_refund_reversed": "Refund reversed",
}


class _Statement(_Rows):
    """One line per change, with the balance after it. Without a supplier there
    is nothing to state, so there are no lines."""

    def _all(
        self, db: Session, scope: TenantScope, query: DatasetQuery
    ) -> list[dict[str, object]]:
        tenant_id = scope.tenant_id
        if not query.filters.get("supplier"):
            return []
        supplier = _party_of(db, tenant_id, query.filters["supplier"])
        events = db.scalars(
            select(LiabilityEvent)
            .where(
                LiabilityEvent.tenant_id == tenant_id,
                LiabilityEvent.supplier_ref == supplier,
            )
            .order_by(LiabilityEvent.occurred_at, LiabilityEvent.id)
        ).all()
        numbers: dict[UUID, str] = {}
        for model in (SupplierInvoice, CreditNote, SupplierPayment):
            numbers.update(
                db.execute(
                    select(model.id, model.number).where(
                        model.tenant_id == tenant_id,
                        model.id.in_([e.document_id for e in events]),
                    )
                ).all()
            )
        balance: dict[str, Decimal] = defaultdict(Decimal)
        opening: dict[str, Decimal] = defaultdict(Decimal)
        lines: list[dict[str, object]] = []
        for event in events:
            day = company_day(db, tenant_id, event.occurred_at)
            balance[event.currency_code] += event.amount
            if query.period_start and day < query.period_start:
                opening[event.currency_code] += event.amount
                continue
            if query.period_end and day > query.period_end:
                continue
            lines.append(
                {
                    "date": day,
                    "what": _EVENT_WORDS.get(
                        event.event_kind,
                        event.event_kind.replace("_", " ").capitalize(),
                    ),
                    "reference": numbers.get(event.document_id)
                    or event.source_reference,
                    "amount": event.amount,
                    "balance": balance[event.currency_code],
                    "currency": event.currency_code,
                }
            )
        brought = [
            {
                "date": query.period_start,
                "what": "Brought forward",
                "reference": "",
                "amount": None,
                "balance": amount,
                "currency": unit,
            }
            for unit, amount in sorted(opening.items())
        ]
        return [
            {"id": f"{number:07d}", **line}
            for number, line in enumerate((*brought, *lines))
        ]


_SUPPLIER = SourceFilter("supplier", reads=())


def _money(name: str, label: str) -> SourceColumn:
    return SourceColumn(name, type=ColumnType.MONEY, label=label)


_AGE_COLUMNS = (
    ("not_due", "Not due"),
    ("days_30", "1 to 30 days"),
    ("days_60", "31 to 60 days"),
    ("days_90", "61 to 90 days"),
    (_OVER, "Over 90 days"),
    ("credit", "Unused credit"),
    ("advance", "Advances"),
    ("net", "Left to pay"),
)
_AGE_SHOWN = ("supplier", *(n for n, _ in _AGE_COLUMNS), "currency")
_STATEMENT_SHOWN = ("date", "what", "reference", "amount", "balance", "currency")

DATASETS = (
    Dataset(
        code="payables.ageing",
        label="Supplier ageing",
        permission=READ,
        export_permission=EXPORT,
        key="id",
        order=("id",),
        reader=_Ageing(),
        filters=(_SUPPLIER,),
        columns=(
            SourceColumn("id", label="Id"),
            SourceColumn("supplier", label="Supplier"),
            *(_money(name, label) for name, label in _AGE_COLUMNS),
            SourceColumn("currency", label="Currency"),
        ),
        currencies={name: "currency" for name, _ in _AGE_COLUMNS},
    ),
    Dataset(
        code="payables.statement",
        label="Supplier statement",
        permission=READ,
        export_permission=EXPORT,
        key="id",
        order=("id",),
        dated=True,
        reader=_Statement(),
        filters=(_SUPPLIER,),
        columns=(
            SourceColumn("id", label="Id"),
            SourceColumn("date", type=ColumnType.DATE, label="Date"),
            SourceColumn("what", label="What"),
            SourceColumn("reference", label="Reference"),
            _money("amount", "Amount"),
            _money("balance", "Balance"),
            SourceColumn("currency", label="Currency"),
        ),
        currencies={"amount": "currency", "balance": "currency"},
    ),
)


def _report(
    code: str, title: str, address: str, data: str, columns: Any, totals: Any
) -> Report:
    return Report(
        code=code,
        title=LocalizedText(f"{data}.title", title),
        address=address,
        read=READ,
        data=data,
        columns=columns,
        totals=totals,
        filters=("supplier",),
    )


AGEING = _report(
    "payables_reports.ageing",
    "Supplier ageing",
    "/payables/ageing",
    "payables.ageing",
    _AGE_SHOWN,
    tuple(name for name, _ in _AGE_COLUMNS),
)
STATEMENT = _report(
    "payables_reports.statement",
    "Supplier statement",
    "/payables/statement",
    "payables.statement",
    _STATEMENT_SHOWN,
    ("amount",),
)

router = APIRouter(tags=["web"])
for _page_of in (AGEING, STATEMENT):
    page_slot(router, _page_of)

SURFACE = WebSurfaceContribution(
    code="payables_reports",
    facet="staff_admin",
    routers=(router,),
    pages=(AGEING.web_page, STATEMENT.web_page),
    navigation=(nav_item(AGEING, order=300), nav_item(STATEMENT, order=310)),
    supported_ui_contract_versions=frozenset({1}),
)


def _by_supplier(db: Session, tenant_id: UUID, ids: Iterable[UUID]) -> dict[UUID, str]:
    return {
        row.id: str(row.supplier)
        for row in db.scalars(
            select(SupplierTerms).where(
                SupplierTerms.tenant_id == tenant_id,
                SupplierTerms.id.in_(list(ids)),
            )
        )
    }


def _figures(
    db: Session, scope: Any, ids: Iterable[UUID], names: tuple[str, ...]
) -> dict[UUID, str]:
    refs = _by_supplier(db, scope.tenant_id, ids)
    today = company_day(db, scope.tenant_id, datetime.now(UTC))
    found = ageing(db, scope.tenant_id, today)
    out: dict[UUID, str] = {}
    for record, ref in refs.items():
        said = [
            f"{unit} {total}"
            for (party, unit), row in sorted(found.items())
            if party == ref and (total := sum(row.get(name, 0) for name in names))
        ]
        out[record] = "; ".join(said)
    return out


def balance_column(
    db: Session, scope: Any, ids: Iterable[UUID], viewer: Any
) -> dict[UUID, str]:
    return _figures(db, scope, ids, ("net",))


def overdue_column(
    db: Session, scope: Any, ids: Iterable[UUID], viewer: Any
) -> dict[UUID, str]:
    return _figures(db, scope, ids, ("days_30", "days_60", "days_90", _OVER))


def _booked_lines(ctx: Any, *where: Any) -> list[Any]:
    """Currency, quantity, price and order line of the lines of booked bills."""
    return list(
        ctx.db.execute(
            select(
                SupplierBill.currency_code,
                SupplierBillLine.billed,
                SupplierBillLine.unit_price,
                SupplierBillLine.order_line,
            )
            .join(SupplierBillLine, SupplierBillLine.bill == SupplierBill.id)
            .where(
                SupplierBill.tenant_id == ctx.tenant_id,
                SupplierBillLine.tenant_id == ctx.tenant_id,
                SupplierBill.status == BillStatus.BOOKED,
                *where,
            )
        ).all()
    )


def _credited(ctx: Any, *where: Any) -> list[Any]:
    """The same of booked credits typed by hand, as less."""
    return [
        (unit, -credited, price, None)
        for unit, credited, price in ctx.db.execute(
            select(
                SupplierCredit.currency_code,
                SupplierCreditLine.credited,
                SupplierCreditLine.unit_price,
            )
            .join(SupplierCreditLine, SupplierCreditLine.credit == SupplierCredit.id)
            .where(
                SupplierCredit.tenant_id == ctx.tenant_id,
                SupplierCreditLine.tenant_id == ctx.tenant_id,
                SupplierCredit.status == CreditStatus.BOOKED,
                *where,
            )
        )
    ]


def _summed(lines: Iterable[Any]) -> list[tuple[str, Decimal]]:
    out: dict[str, Decimal] = defaultdict(Decimal)
    for unit, billed, price, _ in lines:
        out[unit] += (billed * price).quantize(
            Decimal("0.01"), rounding=DEFAULT_ROUNDING
        )
    return sorted(out.items())


class SupplierCost:
    """What a project cost in supplier bills, said to the projects module. A
    line for goods the store keeps is left out: they are counted when the store
    hands them out. Without a store nothing is left out. A line that names no
    project is its order's: the bill takes the place of the accepted work."""

    label = "Supplier bills"
    right = "payables.supplier_bill.read"

    def totals(self, ctx: Any, project_id: UUID) -> list[tuple[str, Decimal]]:
        theirs: Any = SupplierBillLine.project_id == project_id
        ordered_for = bound_project_lines()
        if ordered_for is not None:
            lines = ordered_for(ctx.db, ctx.tenant_id, project_id)
            theirs = or_(
                theirs,
                and_(
                    SupplierBillLine.project_id.is_(None),
                    SupplierBillLine.order_line.in_(sorted(lines)),
                ),
            )
        found = _booked_lines(ctx, theirs)
        goods = bound_goods()
        if goods is not None:
            ordered = [UUID(row[3]) for row in found if row[3]]
            kept = goods(ctx.db, ctx.tenant_id, ordered)
            found = [r for r in found if not r[3] or UUID(r[3]) not in kept]
        credited = _credited(ctx, SupplierCreditLine.project_id == project_id)
        return _summed((*found, *credited))


class SupplierVehicleCost:
    """What a vehicle cost in supplier bills, said to the assets module. Stock
    issues name no vehicle, so every line that does counts here."""

    label = "Supplier bills"
    right = "payables.supplier_bill.read"

    def totals(self, ctx: Any, vehicle_id: UUID) -> list[tuple[str, Decimal]]:
        return _summed(
            (
                *_booked_lines(ctx, SupplierBillLine.vehicle_id == vehicle_id),
                *_credited(ctx, SupplierCreditLine.vehicle_id == vehicle_id),
            )
        )


__all__ = [
    "DATASETS",
    "EXPORT",
    "READ",
    "SURFACE",
    "SupplierCost",
    "SupplierVehicleCost",
    "ageing",
    "balance_column",
    "overdue_column",
]
