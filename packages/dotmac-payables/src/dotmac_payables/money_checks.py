"""Payables' money checks (one list with the exceptions page)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Final
from uuid import UUID

from dotmac_kernel.money_checks import (
    MoneyCheck,
    MoneyRow,
    MoneyTotal,
    register_money_checks,
    register_money_totals,
)
from dotmac_kernel.settings_models import SettingDomain, SettingValueType
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_payables.models import SCHEMA

DRAFT_BILL_DAYS: Final = SettingSpec(
    domain=SettingDomain("payables"),
    key="draft_bill_days",
    value_type=SettingValueType.integer,
    default=180,
    min_value=0,
    max_value=3650,
    label="Days a draft supplier bill may wait before it is listed",
)
register_specs([DRAFT_BILL_DAYS])


def _drafts_left(db: Session, tenant_id: UUID) -> tuple[MoneyRow, ...]:
    """Supplier bills typed and neither booked nor cancelled in time."""
    from dotmac_payables.records import BillStatus, SupplierBill

    days = int(resolve(db, DRAFT_BILL_DAYS, tenant_id=tenant_id))
    rows = db.execute(
        select(SupplierBill.id, SupplierBill.created_at)
        .where(
            SupplierBill.tenant_id == tenant_id,
            SupplierBill.status == BillStatus.DRAFT,
            SupplierBill.created_at <= datetime.now(UTC) - timedelta(days=days),
        )
        .order_by(SupplierBill.created_at, SupplierBill.id)
    )
    return tuple(MoneyRow(str(row.id), row.created_at, None) for row in rows)


def _releases(
    table: str,
    key: str,
    kind: str,
    day: str,
    source: str,
    sign: str,
    currency: str = "s.currency_code",
    join: str = "",
) -> str:
    """Deferred input tax moved from one account to the other; ``sign`` of the
    release account."""
    return f"""
        SELECT x.account, {sign} x.side * t.amount AS amount, {day} AS day,
               {currency} AS currency
        FROM {SCHEMA}.{table} t
        JOIN {SCHEMA}.{source} s ON s.tenant_id = t.tenant_id AND s.id = t.{key}
        {join}
        JOIN {SCHEMA}.accounting_receipts r
          ON r.tenant_id = t.tenant_id AND r.document_id = s.id
         AND r.document_kind = '{kind}'
        CROSS JOIN LATERAL (VALUES (t.release_account_ref, 1),
                                   (t.deferral_account_ref, -1)) x(account, side)
        WHERE t.tenant_id = :tenant_id
    """  # noqa: S608 - own schema and literals; values are bound


def _withheld(kind: str, day: str, sign: str) -> str:
    return f"""
        SELECT w.account_ref AS account, {sign} w.amount AS amount, {day} AS day,
               p.currency_code AS currency
        FROM {SCHEMA}.supplier_payment_withholdings w
        JOIN {SCHEMA}.supplier_payments p
          ON p.tenant_id = w.tenant_id AND p.id = w.payment_id
        JOIN {SCHEMA}.accounting_receipts r
          ON r.tenant_id = w.tenant_id AND r.document_id = p.id
         AND r.document_kind = '{kind}'
        WHERE w.tenant_id = :tenant_id
    """  # noqa: S608 - own schema and literals; values are bound


# Every line payables puts on a tax account, debit positive.
_TAX_LINES: Final = " UNION ALL ".join(
    (
        f"""
        -- only the deductible part is on the tax account; the rest is cost
        SELECT l.tax_account_ref AS account,
               coalesce(l.deductible_tax, l.tax_amount) AS amount,
               s.invoice_date AS day, s.currency_code AS currency
        FROM {SCHEMA}.supplier_invoice_lines l
        JOIN {SCHEMA}.supplier_invoices s
          ON s.tenant_id = l.tenant_id AND s.id = l.invoice_id
        JOIN {SCHEMA}.accounting_receipts r
          ON r.tenant_id = l.tenant_id AND r.document_id = s.id
         AND r.document_kind = 'supplier_invoice'
        WHERE l.tenant_id = :tenant_id
          AND coalesce(l.deductible_tax, l.tax_amount) > 0
        """,  # noqa: S608 - own schema and literals; values are bound
        # a split credit note: the part still deferred, then the part claimed
        f"""
        SELECT x.account, -x.amount AS amount, c.credit_date AS day,
               c.currency_code AS currency
        FROM {SCHEMA}.credit_note_lines l
        JOIN {SCHEMA}.credit_notes c
          ON c.tenant_id = l.tenant_id AND c.id = l.credit_note_id
        JOIN {SCHEMA}.accounting_receipts r
          ON r.tenant_id = l.tenant_id AND r.document_id = c.id
         AND r.document_kind = 'credit_note'
        LEFT JOIN {SCHEMA}.credit_note_tax_splits t
          ON t.tenant_id = l.tenant_id AND t.credit_note_id = c.id
         AND t.line_number = l.line_number
        CROSS JOIN LATERAL (VALUES
            (l.tax_account_ref,
             coalesce(t.deferred_amount, l.deductible_tax, l.tax_amount)),
            (t.release_account_ref, coalesce(t.released_amount, 0))
        ) x(account, amount)
        WHERE l.tenant_id = :tenant_id AND l.tax_amount > 0 AND x.amount <> 0
        """,  # noqa: S608 - own schema and literals; values are bound
        _withheld("supplier_payment", "p.value_date", "-"),
        _withheld("supplier_payment_reversal", "p.reversal_date", "+"),
        _releases(
            "supplier_payment_tax_releases",
            "payment_id",
            "supplier_payment",
            "s.value_date",
            "supplier_payments",
            "+",
        ),
        _releases(
            "supplier_payment_tax_releases",
            "payment_id",
            "supplier_payment_reversal",
            "s.reversal_date",
            "supplier_payments",
            "-",
        ),
        # D-721: signed rows with their own day; the currency is the use's
        f"""
        SELECT x.account, x.side * t.amount AS amount, t.released_on AS day,
               u.currency_code AS currency
        FROM {SCHEMA}.supplier_advance_tax_releases t
        JOIN {SCHEMA}.supplier_advance_uses u
          ON u.tenant_id = t.tenant_id AND u.id = t.use_id
        CROSS JOIN LATERAL (VALUES (t.release_account_ref, 1),
                                   (t.deferral_account_ref, -1)) x(account, side)
        WHERE t.tenant_id = :tenant_id
        """,  # noqa: S608 - own schema and literals; values are bound
        _releases(
            "credit_application_tax_releases",
            "application_id",
            "supplier_credit_application",
            "(s.applied_at AT TIME ZONE :zone)::date",
            "credit_applications",
            "+",
            currency="c.currency_code",
            join=f"JOIN {SCHEMA}.credit_notes c "
            "ON c.tenant_id = s.tenant_id AND c.id = s.credit_note_id",
        ),
    )
)

TOTALS: Final = (
    MoneyTotal(
        "payables.suppliers",
        9,
        "payables",
        # each event on the day it was booked: a bill's and a credit note's own
        # date; a payment's and a reversal's company day
        f"""
        SELECT e.currency_code AS currency,
               coalesce(i.liability_account_ref, c.liability_account_ref) AS account,
               sum(e.amount) AS total
        FROM {SCHEMA}.liability_events e
        LEFT JOIN {SCHEMA}.payment_obligations o
          ON o.tenant_id = e.tenant_id AND o.id = e.obligation_id
        LEFT JOIN {SCHEMA}.supplier_invoices i
          ON i.tenant_id = o.tenant_id AND i.id = o.invoice_id
        LEFT JOIN {SCHEMA}.credit_notes c
          ON c.tenant_id = e.tenant_id AND c.id = e.document_id
        WHERE e.tenant_id = :tenant_id
          -- a credit's events name no amount due: they are the note's
          AND (i.id IS NOT NULL
               OR e.event_kind IN ('credit_recognized', 'credit_reversed',
                                   'credit_refunded', 'credit_refund_reversed'))
          AND CASE e.event_kind
                  WHEN 'invoice_recognized' THEN i.invoice_date
                  WHEN 'credit_recognized' THEN c.credit_date
                  ELSE (e.occurred_at AT TIME ZONE :zone)::date
              END <= :day
        GROUP BY 1, 2
        """,  # noqa: S608 - own schema and literals; values are bound
        credit=True,
    ),
    MoneyTotal(
        "payables.tax",
        9,
        "payables",
        f"""
        SELECT currency, account, sum(amount) AS total
        FROM ({_TAX_LINES}) lines WHERE day <= :day
        GROUP BY currency, account
        """,  # noqa: S608 - own schema and literals; values are bound
        owner="payables",
        own=True,
        tax=True,
    ),
)

CHECKS: Final = (
    MoneyCheck(
        "payables.draft_bill_not_booked",
        2,
        "payables",
        "payables.supplier_bill.change",
        "Book the bill or cancel it.",
        rows=_drafts_left,
        tables=("mod_payables.supplier_bills",),
        kind="payables.supplier_bill",
    ),
    MoneyCheck(
        "payables.payment_spread",
        3,
        "payables",
        "payables.supplier_payment.pay",
        "Reverse the payment and record it again.",
        f"""
        SELECT coalesce(min(s.id::text), p.id::text) AS record,
               p.prepared_at AS since, p.gross_amount - sum(a.amount) AS amount
        FROM {SCHEMA}.supplier_payments p
        JOIN {SCHEMA}.supplier_payment_allocations a
          ON a.tenant_id = p.tenant_id AND a.payment_id = p.id
        LEFT JOIN {SCHEMA}.supplier_payment_sheets s
          ON s.tenant_id = p.tenant_id AND s.payment = p.id::text
        WHERE p.tenant_id = :tenant_id
        GROUP BY p.id, p.prepared_at, p.gross_amount
        HAVING sum(a.amount) > p.gross_amount OR min(a.amount) < 0
        """,  # noqa: S608 - own schema and literals; values are bound
        kind="payables.supplier_payment",
    ),
    MoneyCheck(
        "payables.credit_available_is_its_rows",
        3,
        "payables",
        "payables.supplier_credit.book",
        "Reverse the credit and book it again.",
        f"""
        WITH said AS (
          SELECT n.id AS record, n.approved_at AS since, n.available_amount,
                 CASE WHEN EXISTS (
                        SELECT 1 FROM {SCHEMA}.credit_note_reversals w
                        WHERE w.tenant_id = n.tenant_id AND w.credit_note_id = n.id)
                      THEN 0
                      ELSE n.total_amount - coalesce((
                        SELECT sum(a.amount) FROM {SCHEMA}.credit_applications a
                        WHERE a.tenant_id = n.tenant_id AND a.credit_note_id = n.id
                          AND NOT EXISTS (
                            SELECT 1 FROM {SCHEMA}.credit_application_reversals r
                            WHERE r.tenant_id = a.tenant_id
                              AND r.application_id = a.id)), 0)
                        - coalesce((
                        SELECT sum(f.refunded) FROM {SCHEMA}.supplier_refunds f
                        JOIN {SCHEMA}.supplier_credits c
                          ON c.tenant_id = f.tenant_id AND c.id = f.credit
                        WHERE f.tenant_id = n.tenant_id AND f.status = 'recorded'
                          AND upper(c.number) = n.number), 0)
                 END AS from_rows
          FROM {SCHEMA}.credit_notes n
          WHERE n.tenant_id = :tenant_id AND n.status = 'APPROVED'
            AND NOT EXISTS (
              SELECT 1 FROM {SCHEMA}.historical_credit_receipts h
              WHERE h.tenant_id = n.tenant_id AND h.credit_note_id = n.id)
        )
        SELECT record, since, available_amount - from_rows AS amount
        FROM said WHERE available_amount <> from_rows
        """,  # noqa: S608 - own schema and literals; values are bound
    ),
)

register_money_checks(*CHECKS)
register_money_totals(*TOTALS)

__all__ = ["CHECKS"]
