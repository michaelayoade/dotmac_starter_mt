"""Billing's lists for the report builder and exports.

Invoice and credit note lines, payments, and what is open at a chosen day.
Every amount names its currency, so nothing is added up across currencies.

What is open is worked out from the records as they stood at the end of the
chosen day (the last day of the period asked, else today), in the company's
time zone, so a past month reads as it did then.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, time, timedelta
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.dataset_query import QueryFilter, QueryJoin, field, query_dataset
from dotmac_kernel.datasets import (
    ColumnType,
    Dataset,
    DatasetPage,
    DatasetQuery,
    SourceColumn,
)
from dotmac_kernel.report_declarations import ReportDefinition, ReportShape, Total
from dotmac_kernel.settings_models import SettingDomain, SettingValueType
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve
from sqlalchemy import and_, case, text
from sqlalchemy.orm import Session, aliased

from dotmac_billing import models
from dotmac_billing.money_checks import CERTIFICATE_WAIT_DAYS
from dotmac_billing.month import NOT_BILLED
from dotmac_billing.open_amount import open_amount, withholding_kept

READ: Final = "billing.report.read"

AGE_BANDS = SettingSpec(
    domain=SettingDomain("billing"),
    key="age_bands_days",
    value_type=SettingValueType("string"),
    default="30,60,90",
    label="Days that end each age band of what is owed",
)
register_specs([AGE_BANDS])

_line: Any = models.DocumentLine
_doc: Any = models.BillingDocument
_charge: Any = models.RatedObligation
_pay: Any = models.ConfirmedSettlement
_CREDIT = _doc.document_kind == "credit_note"
#: A credit note's line names no charge: the credited line's is shown.
_credited: Any = aliased(models.DocumentLine)
_credited_charge: Any = aliased(models.RatedObligation)
_MONEY: Final = ColumnType.MONEY

LINES: Final = query_dataset(
    code="billing.report_lines",
    label="Invoice and credit note lines",
    permission=READ,
    model=_line,
    organisation=_line.tenant_id,
    key="id",
    every_reader_sees_all=True,
    period=_doc.issued_at,
    joins=(
        QueryJoin(
            _doc,
            and_(_doc.tenant_id == _line.tenant_id, _doc.id == _line.document_id),
        ),
        QueryJoin(
            _charge,
            and_(
                _charge.tenant_id == _line.tenant_id,
                _charge.id == _line.obligation_id,
            ),
        ),
        QueryJoin(
            _credited,
            and_(
                _credited.tenant_id == _line.tenant_id,
                _credited.id == _line.credits_line_id,
            ),
        ),
        QueryJoin(
            _credited_charge,
            and_(
                _credited_charge.tenant_id == _credited.tenant_id,
                _credited_charge.id == _credited.obligation_id,
            ),
        ),
    ),
    fields=(
        field("id", _line.id, "Id"),
        field("number", _doc.document_number, "Number"),
        field("kind", _doc.document_kind, "Kind"),
        field("state", _doc.lifecycle, "State"),
        field("issued_at", _doc.issued_at, "Issued", ColumnType.DATETIME),
        field("account_id", _line.billing_account_id, "Billing account"),
        field("description", _line.description, "Description"),
        field("quantity", _line.quantity, "Quantity", ColumnType.DECIMAL),
        # as written on the line; the three after take a credit note off
        field("line_net", _line.pre_tax_amount, "As written, before tax", _MONEY),
        field("line_tax", _line.tax_amount, "As written, tax", _MONEY),
        field("line_total", _line.total_amount, "As written", _MONEY),
        field(
            "net",
            case((_CREDIT, -_line.pre_tax_amount), else_=_line.pre_tax_amount),
            "Before tax",
            ColumnType.MONEY,
        ),
        field(
            "tax",
            case((_CREDIT, -_line.tax_amount), else_=_line.tax_amount),
            "Tax",
            ColumnType.MONEY,
        ),
        field(
            "total",
            case((_CREDIT, -_line.total_amount), else_=_line.total_amount),
            "Total",
            ColumnType.MONEY,
        ),
        field("currency", _line.currency, "Currency"),
        field("charge", _charge.charge_component, "Charge"),
        field("credited_charge", _credited_charge.charge_component, "Charge credited"),
        field("price_version", _charge.price_version_id, "Price"),
        field("service", _charge.service_ref, "Service"),
        field("source_kind", _charge.source_kind, "From"),
        field("timing", _charge.collection_timing, "Paid ahead or after"),
    ),
    filters=(
        QueryFilter("currency", "equals", ("currency",)),
        QueryFilter("state", "equals", ("state",)),
        QueryFilter("kind", "equals", ("kind",)),
    ),
    currencies={
        name: "currency"
        for name in ("line_net", "line_tax", "line_total", "net", "tax", "total")
    },
)

PAYMENTS: Final = query_dataset(
    code="billing.report_payments",
    label="Payments received",
    permission=READ,
    model=_pay,
    organisation=_pay.tenant_id,
    key="id",
    every_reader_sees_all=True,
    period=_pay.occurred_at,
    fields=(
        field("id", _pay.id, "Id"),
        field("account_id", _pay.billing_account_id, "Billing account"),
        field("received_at", _pay.occurred_at, "Received", ColumnType.DATETIME),
        field("source", _pay.source_system, "Came by"),
        field("amount", _pay.amount, "Amount", ColumnType.MONEY),
        field("currency", _pay.currency, "Currency"),
    ),
    filters=(QueryFilter("currency", "equals", ("currency",)),),
    currencies={"amount": "currency"},
)

_S = models.SCHEMA
# Each invoice issued by :until and not voided by then, less what was paid,
# credited and withheld by then.
_OPEN: Final = f"""
    SELECT d.id, d.document_number, d.billing_account_id, d.currency,
           d.issued_at, d.due_at, d.grand_total,
           -- the part that waits for a certificate, part of open_amount
           {withholding_kept()} AS kept,
           -- as the account's latest document named them
           (SELECT l.customer_snapshot ->> 'legal_name' FROM {_S}.documents l
            WHERE l.tenant_id = d.tenant_id
              AND l.billing_account_id = d.billing_account_id
              AND l.issued_at < :until
            ORDER BY l.issued_at DESC, l.id LIMIT 1) AS customer,
           greatest({open_amount(until=True)}
           -- a credit note that is due and not yet written is owed by nobody
           - coalesce((SELECT sum(q.amount) FROM {_S}.credit_waits q
                       WHERE q.tenant_id = d.tenant_id AND q.document_id = d.id
                         AND q.recorded_at < :until
                         AND (q.ended_at IS NULL OR q.ended_at >= :until)), 0),
           0) AS open_amount
    FROM {_S}.documents d
    WHERE d.tenant_id = :tenant_id AND d.document_kind = 'invoice'
      AND d.issued_at < :until
      AND NOT EXISTS (
          SELECT 1 FROM {_S}.document_events v
          WHERE v.tenant_id = d.tenant_id AND v.document_id = d.id
            AND v.event_kind = 'voided' AND v.occurred_at < :until)
"""  # noqa: S608 - own schema and literals; values are bound
# The invoices, and apart from them the money of each account that is on none:
# it is never taken off an age.
_OWED: Final = f"""
    SELECT o.id, o.document_number, o.billing_account_id, o.currency,
           o.issued_at, o.due_at, o.grand_total, o.customer,
           o.open_amount - least(o.kept, o.open_amount) AS open_amount,
           least(o.kept, o.open_amount) AS certificate,
           CAST(0 AS numeric) AS unused
    FROM ({_OPEN}) o
    UNION ALL
    SELECT e.billing_account_id, NULL, e.billing_account_id, e.currency,
           NULL, NULL, NULL,
           (SELECT l.customer_snapshot ->> 'legal_name' FROM {_S}.documents l
            WHERE l.tenant_id = :tenant_id
              AND l.billing_account_id = e.billing_account_id
              AND l.issued_at < :until
            ORDER BY l.issued_at DESC, l.id LIMIT 1),
           0, 0, sum(e.amount_delta)
    FROM {_S}.posting_effects e
    WHERE e.tenant_id = :tenant_id AND e.lane = 'available_credit'
      AND e.created_at < :until
    GROUP BY e.billing_account_id, e.currency
"""  # noqa: S608 - own schema and literals; values are bound
UNUSED: Final = "unused money"
#: The age of an invoice with nothing left but the part kept back.
AWAITED: Final = "certificate awaited"


def band(days_late: int, ends: Sequence[int]) -> str:
    """``not due``, or the band the days late fall in: ``1-30`` ... ``90+``."""
    if days_late <= 0:
        return "not due"
    first = 1
    for end in ends:
        if days_late <= end:
            return f"{first}-{end}"
        first = end + 1
    return f"{ends[-1]}+"


class _OpenReader:
    """Only invoices with something open at the chosen day."""

    def _asked(
        self, db: Session, scope: TenantScope, query: DatasetQuery
    ) -> tuple[str, dict[str, Any], Any]:
        day = query.period_end or query.moment.astimezone(query.zone).date()
        until = datetime.combine(day + timedelta(days=1), time(), tzinfo=query.zone)
        params: dict[str, Any] = {"tenant_id": scope.tenant_id, "until": until}
        where = ["(o.open_amount <> 0 OR o.certificate <> 0 OR o.unused <> 0)"]
        if query.period_start:
            params["start"] = datetime.combine(
                query.period_start, time(), tzinfo=query.zone
            )
            where.append("o.issued_at >= :start")
        if query.ids:
            params["ids"] = [UUID(item) for item in query.ids]
            where.append("o.id = ANY(:ids)")
        if currency := query.filters.get("currency"):
            params["currency"] = currency
            where.append("o.currency = :currency")
        sql = f"SELECT * FROM ({_OWED}) o WHERE {' AND '.join(where)}"  # noqa: S608 - literals above; values are bound
        return sql, params, day

    def count(self, db: Session, scope: TenantScope, query: DatasetQuery) -> int:
        sql, params, _ = self._asked(db, scope, query)
        counted = f"SELECT count(*) FROM ({sql}) n"  # noqa: S608 - built above
        return int(db.execute(text(counted), params).scalar_one())

    def page(self, db: Session, scope: TenantScope, query: DatasetQuery) -> DatasetPage:
        sql, params, day = self._asked(db, scope, query)
        if query.after is not None:
            sql += " AND o.id > :after"
            params["after"] = UUID(query.after)
        params["most"] = query.limit + 1
        found = db.execute(text(sql + " ORDER BY o.id LIMIT :most"), params).all()
        said = str(resolve(db, AGE_BANDS, tenant_id=scope.tenant_id))
        ends = sorted({int(x) for x in said.split(",") if x.strip()}) or [30]
        wait = int(resolve(db, CERTIFICATE_WAIT_DAYS, tenant_id=scope.tenant_id))
        rows = []
        for row in found[: query.limit]:
            late = 0
            if row.due_at is not None:
                late = (day - row.due_at.astimezone(query.zone).date()).days
            waited = ""
            if row.certificate:
                since = (day - row.issued_at.astimezone(query.zone).date()).days
                waited = f"over {wait} days" if since > wait else f"within {wait} days"
            if row.document_number is None:
                age = UNUSED
            elif row.certificate and not row.open_amount:
                age = AWAITED
                late = 0
            else:
                age = band(late, ends)
            rows.append(
                {
                    "id": str(row.id),
                    "number": row.document_number or "",
                    "account_id": str(row.billing_account_id),
                    "customer": row.customer or "",
                    "issued_at": row.issued_at,
                    "due_at": row.due_at,
                    "days_late": max(late, 0),
                    "age": age,
                    "as_at": day,
                    "total": row.grand_total,
                    "open": row.open_amount,
                    "certificate": row.certificate,
                    "certificate_age": waited,
                    "unused": row.unused,
                    "currency": row.currency,
                }
            )
        more = len(found) > query.limit
        return DatasetPage(rows, rows[-1]["id"] if more else None)


def _column(name: str, label: str, kind: ColumnType = ColumnType.TEXT) -> SourceColumn:
    return SourceColumn(name, type=kind, label=label)


OPEN_ITEMS: Final = Dataset(
    code="billing.report_open_items",
    label="What customers owe, by age",
    permission=READ,
    reader=_OpenReader(),
    key="id",
    order=("id",),
    dated=True,
    columns=(
        _column("id", "Id"),
        _column("as_at", "Seen from", ColumnType.DATE),
        _column("number", "Number"),
        _column("account_id", "Billing account"),
        SourceColumn("customer", label="Customer", private=True),
        _column("issued_at", "Issued", ColumnType.DATETIME),
        _column("due_at", "Due", ColumnType.DATETIME),
        _column("days_late", "Days late", ColumnType.INTEGER),
        _column("age", "Age"),
        _column("total", "Invoiced", ColumnType.MONEY),
        _column("open", "Open", ColumnType.MONEY),
        _column("certificate", "Awaiting certificate", ColumnType.MONEY),
        _column("certificate_age", "Certificate awaited"),
        _column("unused", "Unused money", ColumnType.MONEY),
        _column("currency", "Currency"),
    ),
    currencies={
        name: "currency" for name in ("total", "open", "certificate", "unused")
    },
)

# Unpaid invoices beside what the postings say is receivable, at the same moment,
# account by account so that two opposite differences cannot hide each other.
# The cause known here: balances brought in at the opening have no invoice.
_CHECK: Final = f"""
    SELECT k.currency,
           sum(k.unpaid) AS unpaid,
           sum(k.certificate) AS certificate,
           sum(k.books) AS books,
           sum(k.opening) AS opening,
           count(*) FILTER (WHERE k.books - k.unpaid <> 0) AS accounts
    FROM (
        SELECT x.currency, x.billing_account_id, sum(x.unpaid) AS unpaid,
               sum(x.certificate) AS certificate,
               sum(x.books) AS books, sum(x.opening) AS opening
        FROM (
            SELECT o.currency, o.billing_account_id, o.open_amount AS unpaid,
                   0 AS books, 0 AS opening,
                   -- part of unpaid: owed until the certificate comes
                   least(o.kept, o.open_amount) AS certificate
            FROM ({_OPEN}) o
            UNION ALL
            SELECT e.currency, e.billing_account_id, 0, e.amount_delta,
                   CASE WHEN g.group_kind LIKE 'opening%' THEN e.amount_delta
                        ELSE 0 END, 0
            FROM {_S}.posting_effects e
            JOIN {_S}.posting_groups g ON g.tenant_id = e.tenant_id
                 AND g.id = e.posting_group_id
            WHERE e.tenant_id = :tenant_id AND e.lane = 'receivable'
              AND e.created_at < :until
        ) x
        GROUP BY x.currency, x.billing_account_id
    ) k
    GROUP BY k.currency
"""  # noqa: S608 - own schema and literals; values are bound


def _end_of(query: DatasetQuery) -> tuple[Any, datetime]:
    day = query.period_end or query.moment.astimezone(query.zone).date()
    return day, datetime.combine(day + timedelta(days=1), time(), tzinfo=query.zone)


class _CheckReader:
    """One line per currency; a difference is shown, never hidden."""

    def _rows(self, db: Session, scope: TenantScope, query: DatasetQuery) -> list[Any]:
        _, until = _end_of(query)
        sql = f"SELECT * FROM ({_CHECK}) k ORDER BY k.currency"  # noqa: S608
        params = {"tenant_id": scope.tenant_id, "until": until}
        found = db.execute(text(sql), params).all()
        wanted = query.filters.get("currency")
        return [
            row
            for row in found
            if (not wanted or row.currency == wanted)
            and (query.after is None or row.currency > query.after)
            and (not query.ids or row.currency in query.ids)
        ]

    def count(self, db: Session, scope: TenantScope, query: DatasetQuery) -> int:
        return len(self._rows(db, scope, query))

    def page(self, db: Session, scope: TenantScope, query: DatasetQuery) -> DatasetPage:
        found = self._rows(db, scope, query)
        rows = [
            {
                "currency": row.currency,
                "unpaid": row.unpaid,
                "certificate": row.certificate,
                "books": row.books,
                "difference": row.books - row.unpaid,
                "opening": row.opening,
                "unexplained": row.books - row.unpaid - row.opening,
                "accounts": row.accounts,
            }
            for row in found[: query.limit]
        ]
        more = len(found) > query.limit
        return DatasetPage(rows, rows[-1]["currency"] if more else None)


RECEIVABLE_CHECK: Final = Dataset(
    code="billing.report_receivable_check",
    label="Unpaid invoices against the receivable in billing's books",
    permission=READ,
    reader=_CheckReader(),
    key="currency",
    order=("currency",),
    dated=True,
    columns=(
        _column("currency", "Currency"),
        _column("unpaid", "Unpaid invoices", ColumnType.MONEY),
        _column("certificate", "Awaiting certificate", ColumnType.MONEY),
        _column("books", "Receivable in the books", ColumnType.MONEY),
        _column("difference", "Difference", ColumnType.MONEY),
        _column("opening", "Of it, opening balances", ColumnType.MONEY),
        _column("unexplained", "Not explained", ColumnType.MONEY),
        _column("accounts", "Accounts that differ", ColumnType.INTEGER),
    ),
    currencies={
        name: "currency"
        for name in (
            "unpaid",
            "certificate",
            "books",
            "difference",
            "opening",
            "unexplained",
        )
    },
)

# Invoices and credit notes on the day issued, a voided one taken off on the day
# voided, and money on the day received.
_DOCUMENT: Final = """
    SELECT {key} AS key, {at} AS at, {kind} AS kind, d.document_number AS number,
           d.billing_account_id, d.customer_snapshot ->> 'legal_name' AS customer,
           d.currency, {sign} * d.subtotal AS net, {sign} * d.tax_total AS tax,
           {sign} * d.grand_total AS total, 0 AS received
"""
_SIGN: Final = "(CASE WHEN d.document_kind = 'credit_note' THEN -1 ELSE 1 END)"
# Money given back, by the refund's own lines; the number is the payment's.
_MONEY_BACK: Final = f"""
    SELECT {{key}} || g.id, g.occurred_at, {{kind}}, min(s.source_settlement_key),
           g.billing_account_id,
           (SELECT l.customer_snapshot ->> 'legal_name' FROM {_S}.documents l
            WHERE l.tenant_id = g.tenant_id
              AND l.billing_account_id = g.billing_account_id
            ORDER BY l.issued_at DESC, l.id LIMIT 1),
           g.currency, 0, 0, 0, {{sign}} * sum(a.amount_delta)
    FROM {_S}.posting_groups g
    JOIN {_S}.allocation_effects a ON a.tenant_id = g.tenant_id
         AND a.posting_group_id = {{of}} AND a.effect_kind = 'refund'
    JOIN {_S}.confirmed_settlements s ON s.tenant_id = a.tenant_id
         AND s.passed_from_settlement_id IS NULL
         AND s.id = a.settlement_id
    WHERE g.tenant_id = :tenant_id
      -- credit only asked back has not moved: it counts once, when it is sent
      AND NOT EXISTS (SELECT 1 FROM {_S}.pay_back_postings k
                      WHERE k.tenant_id = g.tenant_id AND k.what = 'asked'
                        AND k.posting_group_id
                            = COALESCE(g.reverses_group_id, g.id))
    GROUP BY g.id, g.occurred_at, g.billing_account_id, g.currency, g.tenant_id
"""  # noqa: S608 - own schema; the parts put in are literals below
# A loss at a provider booked by its own command, on its day, and its taking
# back on the day said. A return's own loss is in the return's entry, above.
_LOSS: Final = f"""
    SELECT {{key}} || l.id, CAST(l.{{day}} AS timestamp) AT TIME ZONE
           CAST(:zone AS text), {{kind}}, l.reference, NULL, NULL,
           l.currency, 0, 0, 0, {{sign}} * l.amount
    FROM {_S}.provider_losses l
    WHERE l.tenant_id = :tenant_id AND l.posting_group_id IS NULL
      AND l.{{day}} IS NOT NULL
"""  # noqa: S608 - own schema; the parts put in are literals below
_DAY_BOOK: Final = f"""
    {
    _DOCUMENT.format(
        key="'d:' || d.id",
        at="d.issued_at",
        kind="d.document_kind",
        sign=_SIGN,
    )
}
    FROM {_S}.documents d
    WHERE d.tenant_id = :tenant_id AND d.issued_at IS NOT NULL
      AND d.document_kind IN ('invoice', 'credit_note')
    UNION ALL
    {
    _DOCUMENT.format(
        key="'v:' || d.id",
        at="v.occurred_at",
        kind=(
            f"CASE WHEN starts_with(v.reason, '{NOT_BILLED}') "
            "THEN 'void, period not billed again' ELSE 'void' END"
        ),
        sign="-1 * " + _SIGN,
    )
}
    FROM {_S}.documents d
    JOIN {_S}.document_events v ON v.tenant_id = d.tenant_id
         AND v.document_id = d.id AND v.event_kind = 'voided'
    WHERE d.tenant_id = :tenant_id AND d.issued_at IS NOT NULL
      AND d.document_kind IN ('invoice', 'credit_note')
    UNION ALL
    SELECT 'r:' || s.id, s.occurred_at, 'receipt', s.source_settlement_key,
           s.billing_account_id,
           (SELECT l.customer_snapshot ->> 'legal_name' FROM {_S}.documents l
            WHERE l.tenant_id = s.tenant_id
              AND l.billing_account_id = s.billing_account_id
            ORDER BY l.issued_at DESC, l.id LIMIT 1),
           s.currency, 0, 0, 0, s.amount
    FROM {_S}.confirmed_settlements s
    WHERE s.tenant_id = :tenant_id AND s.passed_from_settlement_id IS NULL
    UNION ALL
    -- refunds and payments taken back, on their own day
    {_MONEY_BACK.format(key="'m:'", of="g.id", sign="-1", kind="'money given back'")}
    UNION ALL
    -- and one of those reversed
    {
    _MONEY_BACK.format(
        key="'u:'", of="g.reverses_group_id", sign="1", kind="'refund reversed'"
    )
}
    UNION ALL
    -- credit paid back, on the day it was sent; and one the bank returned
    SELECT CASE WHEN g.group_kind = 'reversal' THEN 'r:' ELSE 'p:' END || g.id,
           g.occurred_at,
           CASE WHEN g.group_kind = 'reversal' THEN 'refund reversed'
                ELSE 'money given back' END,
           g.source_ref, g.billing_account_id, NULL, g.currency, 0, 0, 0,
           CASE WHEN g.group_kind = 'reversal' THEN p.amount ELSE -p.amount END
    FROM {_S}.posting_groups g
    JOIN {_S}.pay_back_postings p ON p.tenant_id = g.tenant_id
         AND p.what IN ('paid', 'owed', 'loss')
         AND p.posting_group_id = COALESCE(g.reverses_group_id, g.id)
    WHERE g.tenant_id = :tenant_id
    UNION ALL
    {_LOSS.format(key="'l:'", day="day", sign="-1", kind="'loss at a provider'")}
    UNION ALL
    {_LOSS.format(key="'k:'", day="unbooked_on", sign="1", kind="'loss taken back'")}
    UNION ALL
    -- opening credit paid back: no payment of this application stands behind it
    SELECT 'o:' || g.id, g.occurred_at, 'money given back', g.source_ref,
           g.billing_account_id, NULL, g.currency, 0, 0, 0, sum(e.amount_delta)
    FROM {_S}.posting_groups g
    JOIN {_S}.posting_effects e ON e.tenant_id = g.tenant_id
         AND e.posting_group_id = g.id
    WHERE g.tenant_id = :tenant_id AND g.group_kind = 'opening_cash_refunded'
    GROUP BY g.id, g.occurred_at, g.source_ref, g.billing_account_id, g.currency
"""  # noqa: S608 - own schema and literals; values are bound


class _DayBookReader:
    def _asked(
        self, scope: TenantScope, query: DatasetQuery
    ) -> tuple[str, dict[str, Any]]:
        _, until = _end_of(query)
        params: dict[str, Any] = {
            "tenant_id": scope.tenant_id,
            "until": until,
            "zone": str(query.zone),  # a day without a time begins in it
        }
        where = ["b.at < :until"]
        if query.period_start:
            params["start"] = datetime.combine(
                query.period_start, time(), tzinfo=query.zone
            )
            where.append("b.at >= :start")
        if query.ids:
            params["ids"] = list(query.ids)
            where.append("b.key = ANY(:ids)")
        if currency := query.filters.get("currency"):
            params["currency"] = currency
            where.append("b.currency = :currency")
        sql = f"SELECT * FROM ({_DAY_BOOK}) b WHERE {' AND '.join(where)}"  # noqa: S608
        return sql, params

    def count(self, db: Session, scope: TenantScope, query: DatasetQuery) -> int:
        sql, params = self._asked(scope, query)
        counted = f"SELECT count(*) FROM ({sql}) n"  # noqa: S608 - built above
        return int(db.execute(text(counted), params).scalar_one())

    def page(self, db: Session, scope: TenantScope, query: DatasetQuery) -> DatasetPage:
        sql, params = self._asked(scope, query)
        if query.after is not None:
            sql += " AND b.key > :after"
            params["after"] = query.after
        params["most"] = query.limit + 1
        found = db.execute(text(sql + " ORDER BY b.key LIMIT :most"), params).all()
        rows = [
            {
                "key": row.key,
                "day": row.at.astimezone(query.zone).date(),
                "month": f"{row.at.astimezone(query.zone):%Y-%m}",
                "kind": row.kind,
                "number": row.number or "",
                "account_id": str(row.billing_account_id or ""),
                "customer": row.customer or "",
                "currency": row.currency,
                "net": row.net,
                "tax": row.tax,
                "total": row.total,
                "received": row.received,
            }
            for row in found[: query.limit]
        ]
        more = len(found) > query.limit
        return DatasetPage(rows, rows[-1]["key"] if more else None)


DAY_BOOK: Final = Dataset(
    code="billing.report_day_book",
    label="Sales day book: invoices, credits, receipts and money back",
    permission=READ,
    reader=_DayBookReader(),
    key="key",
    order=("key",),
    dated=True,
    columns=(
        _column("key", "Key"),
        _column("day", "Day", ColumnType.DATE),
        _column("month", "Month"),
        _column("kind", "Kind"),
        _column("number", "Number"),
        _column("account_id", "Billing account"),
        SourceColumn("customer", label="Customer", private=True),
        _column("currency", "Currency"),
        _column("net", "Before VAT", ColumnType.MONEY),
        _column("tax", "VAT", ColumnType.MONEY),
        _column("total", "Invoiced", ColumnType.MONEY),
        _column("received", "Received", ColumnType.MONEY),
    ),
    currencies={name: "currency" for name in ("net", "tax", "total", "received")},
)

DATASETS: Final = (LINES, PAYMENTS, OPEN_ITEMS, RECEIVABLE_CHECK, DAY_BOOK)

REPORTS: Final = (
    ReportDefinition(
        "billing.customer_ageing",
        "What each customer owes, by age",
        ReportShape(
            OPEN_ITEMS.code,
            group_by=("currency", "customer", "account_id", "age"),
            totals=(Total("open"), Total("certificate"), Total("unused")),
        ),
        dashboard="accounting.finance",
    ),
    ReportDefinition(
        "billing.customer_totals",
        "Invoiced and received by customer",
        ReportShape(
            DAY_BOOK.code,
            group_by=("currency", "customer"),
            totals=(Total("total"), Total("received")),
        ),
        dashboard="accounting.finance",
    ),
    ReportDefinition(
        "billing.ageing_check",
        "Unpaid invoices against the books",
        ReportShape(
            RECEIVABLE_CHECK.code,
            columns=(
                "currency",
                "unpaid",
                "certificate",
                "books",
                "difference",
                "opening",
                "unexplained",
                "accounts",
            ),
        ),
    ),
    ReportDefinition(
        "billing.money_per_month",
        "Invoiced and received by month",
        ReportShape(
            DAY_BOOK.code,
            group_by=("currency", "month"),
            totals=(Total("total"), Total("received")),
        ),
        dashboard="accounting.finance",
    ),
    ReportDefinition(
        "billing.sales_day_book",
        "Sales day book",
        ReportShape(
            DAY_BOOK.code,
            group_by=("day", "kind"),
            totals=(Total("net"), Total("tax"), Total("total"), Total("received")),
        ),
    ),
)

__all__ = ["AGE_BANDS", "DATASETS", "READ", "REPORTS", "band"]
