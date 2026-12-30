"""Billing's money checks (one list with the exceptions page)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Final
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.money_checks import (
    MoneyCheck,
    MoneyRow,
    MoneyTotal,
    register_money_checks,
    register_money_totals,
)
from dotmac_kernel.settings_models import SettingDomain, SettingValueType
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve
from dotmac_posting_contracts import (
    OUTPUT_TAX_SETTLED,
    OUTPUT_TAX_UNSETTLED,
    RECEIVABLE,
    WITHHOLDING_RECEIVABLE,
)
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from dotmac_billing import credit_waits
from dotmac_billing.models import (
    SCHEMA,
    BillingDocument,
    DocumentWithholdingComponent,
)
from dotmac_billing.open_amount import open_amount
from dotmac_billing.open_work import UNPAID_INVOICE

#: The owner of billing's posting rules.
_OWNER: Final = "billing"

#: A document's own posting group. A posted draft names it one way, a direct
#: credit note another.
_ITS_GROUP: Final = """
    split_part(g.source_ref, ':', 2) = d.id::text
    AND (split_part(g.source_ref, ':', 1) = 'credit_note'
         OR (split_part(g.source_ref, ':', 1) = 'document'
             AND split_part(g.source_ref, ':', 3) = 'issue'))
"""
#: Documents taken over at opening are booked by the opening, not one by one.
_OWN: Final = "d.authoring_mode NOT IN ('imported_open_item', 'opening_late_item')"

#: The day each posting group is booked on: kept with its consequence; a row from
#: before it was kept counts on the company's day of the posting.
_BOOKED_ON: Final = f"""
    SELECT g.id, coalesce(max(c.booking_day),
                          (g.occurred_at AT TIME ZONE :zone)::date) AS day
    FROM {SCHEMA}.posting_groups g
    LEFT JOIN {SCHEMA}.posting_consequences c
      ON c.tenant_id = g.tenant_id AND c.posting_group_id = g.id
    WHERE g.tenant_id = :tenant_id
    GROUP BY g.id, g.occurred_at
"""  # noqa: S608 - own schema and literals; values are bound

#: VAT on posted documents, on the day each was booked.
_OUTPUT_TAX: Final = f"""
    WITH booked AS ({_BOOKED_ON})
    SELECT d.currency, NULL::text AS account,
           sum(CASE WHEN d.document_kind = 'credit_note'
                    THEN -d.tax_total ELSE d.tax_total END) AS total
    FROM {SCHEMA}.documents d
    WHERE d.tenant_id = :tenant_id AND d.lifecycle = 'issued'
      AND d.document_kind IN ('invoice', 'credit_note') AND {_OWN}
      AND coalesce(
              (SELECT min(b.day) FROM {SCHEMA}.posting_groups g
               JOIN booked b ON b.id = g.id
               WHERE g.tenant_id = d.tenant_id AND {_ITS_GROUP}),
              (d.issued_at AT TIME ZONE :zone)::date) <= :day
    GROUP BY d.currency
"""  # noqa: S608 - own schema and literals; values are bound

# What an issued invoice is still owed: its total less what was paid, credited by
# a credit note or from credit, and withheld.
_OPEN: Final = f"""
    SELECT d.id AS record, d.issued_at AS since, d.obligation_id,
           {open_amount()} AS amount
    FROM {SCHEMA}.documents d
    WHERE d.tenant_id = :tenant_id AND d.document_kind = 'invoice'
      AND d.lifecycle = 'issued'
"""  # noqa: S608 - own schema and literals; values are bound


TOTALS: Final = (
    MoneyTotal(
        "billing.customers",
        9,
        "billing",
        f"""
        WITH booked AS ({_BOOKED_ON}),
        owed AS (
            SELECT d.currency,
                   CASE WHEN d.document_kind = 'credit_note'
                        THEN -d.grand_total ELSE d.grand_total END AS amount,
                   coalesce(
                       (SELECT min(b.day) FROM {SCHEMA}.posting_groups g
                        JOIN booked b ON b.id = g.id
                        WHERE g.tenant_id = d.tenant_id AND {_ITS_GROUP}),
                       (d.issued_at AT TIME ZONE :zone)::date) AS day
            FROM {SCHEMA}.documents d
            WHERE d.tenant_id = :tenant_id AND d.lifecycle = 'issued'
              AND d.document_kind IN ('invoice', 'credit_note')
            UNION ALL
            SELECT a.currency, -a.amount_delta, b.day
            FROM {SCHEMA}.allocation_effects a
            JOIN booked b ON b.id = a.posting_group_id
            WHERE a.tenant_id = :tenant_id AND a.document_id IS NOT NULL
            UNION ALL
            SELECT n.currency, n.availability_delta, b.day
            FROM {SCHEMA}.non_cash_credit_effects n
            JOIN booked b ON b.id = n.posting_group_id
            WHERE n.tenant_id = :tenant_id AND n.document_id IS NOT NULL
            UNION ALL
            SELECT w.currency, -w.amount_delta, b.day
            FROM {SCHEMA}.withholding_discharges w
            JOIN booked b ON b.id = w.posting_group_id
            WHERE w.tenant_id = :tenant_id
        )
        SELECT currency, NULL::text AS account, sum(amount) AS total
        FROM owed WHERE day <= :day GROUP BY currency
        """,  # noqa: S608 - own schema and literals; values are bound
        owner=_OWNER,
        role=RECEIVABLE,
    ),
    MoneyTotal(
        "billing.output_vat",
        9,
        "billing",
        _OUTPUT_TAX,
        owner=_OWNER,
        role=OUTPUT_TAX_UNSETTLED,
        also=(OUTPUT_TAX_SETTLED,),
        credit=True,
        own=True,
        tax=True,
    ),
    MoneyTotal(
        "billing.withheld_from_us",
        9,
        "billing",
        f"""
        WITH booked AS ({_BOOKED_ON})
        SELECT w.currency, NULL::text AS account, sum(w.amount_delta) AS total
        FROM {SCHEMA}.withholding_discharges w
        JOIN booked b ON b.id = w.posting_group_id
        WHERE w.tenant_id = :tenant_id AND b.day <= :day
        GROUP BY w.currency
        """,  # noqa: S608 - own schema and literals; values are bound
        owner=_OWNER,
        role=WITHHOLDING_RECEIVABLE,
        own=True,
        tax=True,
    ),
)

#: Invoices with tax still expected to be withheld (h), beside what is open on
#: them (o) and the unused money on their account (m).
_TAX_EXPECTED: Final = f"""
SELECT o.record, o.since, o.amount
FROM ({_OPEN}) o
JOIN {SCHEMA}.documents d ON d.id = o.record AND d.tenant_id = :tenant_id
JOIN (
    SELECT c.document_id, sum(c.expected) AS expected
    FROM (
        SELECT w.document_id,
               w.tax_amount
               - coalesce((SELECT sum(x.amount_delta)
                    FROM {SCHEMA}.withholding_discharges x
                    WHERE x.tenant_id = w.tenant_id
                      AND x.document_id = w.document_id
                      AND x.tax_source_owner = w.tax_source_owner
                      AND x.determination_ref = w.determination_ref
                      AND x.component_ref = w.component_ref), 0)
               - coalesce((SELECT sum(r.amount_delta)
                    FROM {SCHEMA}.withholding_releases r
                    WHERE r.tenant_id = w.tenant_id
                      AND r.component_id = w.id), 0) AS expected
        FROM {SCHEMA}.document_withholding_components w
        WHERE w.tenant_id = :tenant_id
    ) c
    GROUP BY c.document_id
) h ON h.document_id = o.record
CROSS JOIN LATERAL (
    SELECT coalesce(sum(e.amount_delta), 0) AS unused
    FROM {SCHEMA}.posting_effects e
    WHERE e.tenant_id = :tenant_id AND e.lane = 'available_credit'
      AND e.billing_account_id = d.billing_account_id
      AND e.currency = d.currency
) m
"""  # noqa: S608 - own schema and literals; values are bound

CERTIFICATE_WAIT_DAYS: Final = SettingSpec(
    domain=SettingDomain("billing"),
    key="certificate_wait_days",
    value_type=SettingValueType.integer,
    default=90,
    min_value=0,
    max_value=3650,
    label="Days to wait for a withholding certificate",
)
register_specs([CERTIFICATE_WAIT_DAYS])

DRAFT_WAIT_DAYS: Final = SettingSpec(
    domain=SettingDomain("billing"),
    key="draft_invoice_days",
    value_type=SettingValueType.integer,
    default=180,
    min_value=0,
    max_value=3650,
    label="Days a draft invoice may wait before it is listed",
)
register_specs([DRAFT_WAIT_DAYS])


def _drafts_left(db: Session, tenant_id: UUID) -> tuple[MoneyRow, ...]:
    """Typed invoices nobody issued or withdrew within the setting's days."""
    from dotmac_billing.invoice_draft import DraftStatus, InvoiceDraft

    days = int(resolve(db, DRAFT_WAIT_DAYS, tenant_id=tenant_id))
    rows = db.execute(
        select(InvoiceDraft.id, InvoiceDraft.created_at)
        .where(
            InvoiceDraft.tenant_id == tenant_id,
            InvoiceDraft.status == DraftStatus.DRAFT,
            InvoiceDraft.created_at <= datetime.now(UTC) - timedelta(days=days),
        )
        .order_by(InvoiceDraft.created_at, InvoiceDraft.id)
    )
    return tuple(MoneyRow(str(row.id), row.created_at, None) for row in rows)


def _open_in_books(db: Session, tenant_id: UUID, document_id: UUID) -> Decimal:
    """What is open on one invoice, less a credit note due and not yet written."""
    found = db.execute(
        text(
            f"SELECT {open_amount()} FROM {SCHEMA}.documents d"  # noqa: S608
            " WHERE d.tenant_id = :tenant_id AND d.id = :document_id"
        ),
        {"tenant_id": tenant_id, "document_id": document_id},
    ).scalar_one()
    return Decimal(found) - credit_waits.waiting_amount(db, tenant_id, document_id)


def _certificate_waiting(db: Session, tenant_id: UUID) -> tuple[MoneyRow, ...]:
    """Invoices whose customer's part has waited longer than the setting: a
    person records the certificate, or asks for the money."""
    from dotmac_billing.service import withholding_waiting

    days = int(resolve(db, CERTIFICATE_WAIT_DAYS, tenant_id=tenant_id))
    component = DocumentWithholdingComponent
    rows = db.execute(
        select(BillingDocument.id, BillingDocument.issued_at)
        .join(
            component,
            (component.tenant_id == BillingDocument.tenant_id)
            & (component.document_id == BillingDocument.id),
        )
        .where(
            BillingDocument.tenant_id == tenant_id,
            BillingDocument.lifecycle == "issued",
            BillingDocument.issued_at <= datetime.now(UTC) - timedelta(days=days),
        )
        .distinct()
        .order_by(BillingDocument.issued_at)
    ).all()
    scope = TenantScope(tenant_id)
    found = []
    for document_id, issued_at in rows:
        waits = withholding_waiting(db, scope=scope, document_id=document_id)
        if waits > 0:
            # D-766: only what is still open in the books, at most that: a
            # voided, credited or written-off invoice waits for nothing
            waits = min(waits, _open_in_books(db, tenant_id, document_id))
        if waits > 0:
            found.append(MoneyRow(str(document_id), issued_at, waits))
    return tuple(found)


CHECKS: Final = (
    MoneyCheck(
        "billing.draft_not_issued",
        2,
        "billing",
        "billing.invoice.draft",
        "Issue the draft or withdraw it.",
        rows=_drafts_left,
        tables=("mod_billing.invoice_drafts",),
        kind="billing.invoice_draft",
    ),
    MoneyCheck(
        "billing.certificate_waiting",
        7,
        "billing",
        "billing.tax.record",
        "Record the certificate on the invoice, or say it doesn't come.",
        rows=_certificate_waiting,
        # what the function and open_amount() read (D-1138)
        tables=(
            "mod_billing.documents",
            "mod_billing.document_events",
            "mod_billing.document_withholding_components",
            "mod_billing.withholding_discharges",
            "mod_billing.withholding_releases",
            "mod_billing.credit_waits",
            "mod_billing.allocation_effects",
            "mod_billing.non_cash_credit_effects",
            "mod_billing.opening_cash_effects",
            "mod_billing.opening_receivable_bases",
            "mod_billing.opening_import_receipts",
        ),
        kind="billing.billing_invoice",
    ),
    # Billing keeps what it posts: a consequence beside each posting group, which
    # is sent to the books or waits to be. A document and its order meet in the
    # group; that a kept order reaches the books is the ledger's check.
    MoneyCheck(
        "billing.document_has_its_order",
        2,
        "billing",
        "billing.invoice.post",
        "Void the document and issue it again.",
        f"""
        SELECT d.id AS record, d.issued_at AS since, d.grand_total AS amount
        FROM {SCHEMA}.documents d
        WHERE d.tenant_id = :tenant_id AND d.lifecycle = 'issued'
          AND d.document_kind IN ('invoice', 'credit_note') AND {_OWN}
          AND NOT EXISTS (
              SELECT 1 FROM {SCHEMA}.posting_groups g
              JOIN {SCHEMA}.posting_consequences c
                ON c.tenant_id = g.tenant_id AND c.posting_group_id = g.id
              WHERE g.tenant_id = d.tenant_id AND {_ITS_GROUP})
        """,  # noqa: S608 - own schema and literals; values are bound
    ),
    MoneyCheck(
        "billing.credit_note_waits",
        2,
        "billing",
        "billing.invoice.credit",
        "Switch tax on; the credit note is then written by itself.",
        f"""
        SELECT w.document_id AS record, w.recorded_at AS since, w.amount
        FROM {SCHEMA}.credit_waits w
        WHERE w.tenant_id = :tenant_id AND w.ended_at IS NULL
        """,  # noqa: S608 - own schema; values are bound
    ),
    # A waiting note is written for what can still be credited. Where that was
    # less than what was held out, because another note stood by then, voiding
    # the other one leaves the invoice open for what the payer was not asked.
    MoneyCheck(
        "billing.smaller_credit_note_left_open",
        2,
        "billing",
        "billing.invoice.credit",
        "Put the customer's unused money on the invoice, or credit the rest.",
        f"""
        SELECT w.document_id AS record, w.ended_at AS since,
               w.amount - coalesce(n.grand_total, 0) AS amount
        FROM {SCHEMA}.credit_waits w
        -- a voided note credits nothing
        LEFT JOIN {SCHEMA}.documents n
          ON n.tenant_id = w.tenant_id AND n.id = w.credit_note_id
         AND NOT EXISTS (
             SELECT 1 FROM {SCHEMA}.document_events v
             WHERE v.tenant_id = n.tenant_id AND v.document_id = n.id
               AND v.event_kind = 'voided')
        WHERE w.tenant_id = :tenant_id AND w.ended_at IS NOT NULL
          AND coalesce(n.grand_total, 0) < w.amount
          AND EXISTS (
              SELECT 1 FROM {SCHEMA}.documents
              WHERE documents.tenant_id = w.tenant_id
                AND documents.id = w.document_id AND {UNPAID_INVOICE})
        """,  # noqa: S608 - own schema and declared conditions; values are bound
    ),
    MoneyCheck(
        "billing.paid_days_wait",
        2,
        "billing",
        "billing.invoice.credit",
        "Switch the service's module on; the paid days are then taken back.",
        f"""
        SELECT w.document_id AS record, w.recorded_at AS since,
               d.grand_total AS amount
        FROM {SCHEMA}.paid_time_waits w
        JOIN {SCHEMA}.documents d
          ON d.tenant_id = w.tenant_id AND d.id = w.document_id
        WHERE w.tenant_id = :tenant_id AND w.ended_at IS NULL
        """,  # noqa: S608 - own schema; values are bound
    ),
    MoneyCheck(
        "billing.order_has_its_document",
        2,
        "billing",
        "billing.invoice.post",
        "Take the order back.",
        f"""
        SELECT coalesce(g.source_ref, c.posting_group_id::text) AS record,
               c.created_at AS since, NULL::numeric AS amount
        FROM {SCHEMA}.posting_consequences c
        LEFT JOIN {SCHEMA}.posting_groups g
          ON g.tenant_id = c.tenant_id AND g.id = c.posting_group_id
        WHERE c.tenant_id = :tenant_id AND c.disposition = 'post'
          AND (g.id IS NULL
               OR (split_part(g.source_ref, ':', 1) IN ('document', 'credit_note')
                   AND NOT EXISTS (
                       SELECT 1 FROM {SCHEMA}.documents d
                       WHERE d.tenant_id = c.tenant_id AND d.lifecycle <> 'draft'
                         AND split_part(g.source_ref, ':', 2) = d.id::text)))
        """,  # noqa: S608 - own schema and literals; values are bound
    ),
    # The sending half of 12: what was marked sent is in exactly one total.
    MoneyCheck(
        "billing.one_daily_total",
        12,
        "billing",
        "billing.invoice.post",
        "Take the second total back before the accounting application books it.",
        f"""
        SELECT s.owner || ' ' || s.order_id || ' ' || s.part AS record,
               NULL::timestamptz AS since, NULL::numeric AS amount
        FROM public.booking_orders_sent s
        LEFT JOIN (
            SELECT m ->> 0 AS owner, m ->> 2 AS order_id, m ->> 3 AS part
            FROM {SCHEMA}.daily_totals t
            CROSS JOIN LATERAL json_array_elements(t.content -> 'members') AS m
            WHERE t.tenant_id = :tenant_id
        ) member
          ON member.owner = s.owner AND member.order_id = s.order_id::text
         AND member.part = s.part
        WHERE s.tenant_id = :tenant_id
          -- booked in this app's own books or left to their opening, not sent
          AND s.part NOT IN ('here', 'open', 'oend')
        GROUP BY s.tenant_id, s.owner, s.order_id, s.part
        HAVING (count(member.owner) <> 1
           -- in no total is right for what went into this app's own books
           AND NOT (count(member.owner) = 0 AND EXISTS (
               SELECT 1 FROM public.booking_orders_sent h
               WHERE h.tenant_id = s.tenant_id AND h.owner = s.owner
                 AND h.order_id = s.order_id AND h.part IN ('here', 'open'))))
           -- and what stayed in these books must be in none
           OR (count(member.owner) > 0 AND EXISTS (
               SELECT 1 FROM public.booking_orders_sent h
               WHERE h.tenant_id = s.tenant_id AND h.owner = s.owner
                 AND h.order_id = s.order_id AND h.part IN ('here', 'open')))
        UNION ALL
        -- booked in this app's books and in a total as well
        SELECT 'billing ' || c.id || ' booked here and sent' AS record,
               NULL::timestamptz AS since, NULL::numeric AS amount
        FROM {SCHEMA}.posting_consequences c
        JOIN public.booking_orders_sent h
          ON h.tenant_id = c.tenant_id AND h.owner = 'billing'
         AND h.order_id = c.posting_group_id AND h.part = 'here'
        WHERE c.tenant_id = :tenant_id AND EXISTS (
            SELECT 1 FROM {SCHEMA}.daily_totals t
            CROSS JOIN LATERAL json_array_elements(t.content -> 'members') AS m
            WHERE t.tenant_id = c.tenant_id AND m ->> 0 = 'billing'
              AND m ->> 2 = c.id::text AND m ->> 3 = 'book')
        """,  # noqa: S608 - own schema and literals; values are bound
    ),
    MoneyCheck(
        "billing.payment_spread",
        3,
        "billing",
        "billing.payment.spread",
        "Reverse the allocation that goes over the payment.",
        f"""
        SELECT s.id AS record, min(s.occurred_at) AS since,
               s.amount - sum(a.amount_delta) AS amount
        FROM {SCHEMA}.confirmed_settlements s
        JOIN {SCHEMA}.allocation_effects a
          ON a.tenant_id = s.tenant_id AND a.settlement_id = s.id
        WHERE s.tenant_id = :tenant_id
        GROUP BY s.id, s.amount
        HAVING sum(a.amount_delta) < 0 OR sum(a.amount_delta) > s.amount
        """,  # noqa: S608 - own schema and literals; values are bound
    ),
    # What left a payer's payment for others stands as parts on the customers,
    # less what was refunded on them and what went back: the in-between role is
    # nil. Reads only; nothing is repaired by itself.
    MoneyCheck(
        "billing.passed_on_is_held_by_parts",
        3,
        "billing",
        "billing.payment.for_others",
        "Open the payment for others and take the part back; report it if it stays.",
        f"""
        WITH RECURSIVE chain AS (
            SELECT p.id AS part, g.id AS step, 1 AS depth
            FROM {SCHEMA}.confirmed_settlements p
            JOIN {SCHEMA}.posting_groups g
              ON g.tenant_id = p.tenant_id AND g.group_kind = 'settlement_accepted'
             AND g.source_ref = 'settlement:' || p.id::text
            WHERE p.tenant_id = :tenant_id
              AND p.passed_from_settlement_id IS NOT NULL
            UNION ALL
            SELECT c.part, r.id, c.depth + 1
            FROM chain c
            JOIN {SCHEMA}.posting_groups r
              ON r.tenant_id = :tenant_id AND r.reverses_group_id = c.step
        ),
        refunded AS (
            SELECT a.settlement_id AS part, sum(a.amount_delta) AS amount
            FROM {SCHEMA}.allocation_effects a
            JOIN {SCHEMA}.posting_groups g
              ON g.tenant_id = a.tenant_id AND g.id = a.posting_group_id
            LEFT JOIN {SCHEMA}.posting_groups o
              ON o.tenant_id = g.tenant_id AND o.id = g.reverses_group_id
            WHERE a.tenant_id = :tenant_id
              AND (g.group_kind = 'refund' OR o.group_kind = 'refund')
            GROUP BY a.settlement_id
        ),
        returned AS (
            SELECT a.settlement_id AS part, sum(a.amount_delta) AS amount
            FROM {SCHEMA}.allocation_effects a
            JOIN {SCHEMA}.posting_groups g
              ON g.tenant_id = a.tenant_id AND g.id = a.posting_group_id
            JOIN {SCHEMA}.confirmed_settlements p
              ON p.tenant_id = a.tenant_id AND p.id = a.settlement_id
             AND p.passed_from_settlement_id IS NOT NULL
            WHERE a.tenant_id = :tenant_id AND g.group_kind = 'passed_on'
            GROUP BY a.settlement_id
        ),
        held AS (
            SELECT p.passed_from_settlement_id AS source,
                   sum(p.amount - coalesce(refunded.amount, 0)
                       - coalesce(returned.amount, 0)) AS amount,
                   min(p.occurred_at) AS since
            FROM {SCHEMA}.confirmed_settlements p
            JOIN (SELECT part FROM chain GROUP BY part
                  HAVING max(depth) % 2 = 1) standing ON standing.part = p.id
            LEFT JOIN refunded ON refunded.part = p.id
            LEFT JOIN returned ON returned.part = p.id
            WHERE p.tenant_id = :tenant_id
            GROUP BY p.passed_from_settlement_id
        ),
        drawn AS (
            SELECT a.settlement_id AS source, sum(a.amount_delta) AS amount,
                   min(g.occurred_at) AS since
            FROM {SCHEMA}.allocation_effects a
            JOIN {SCHEMA}.posting_groups g
              ON g.tenant_id = a.tenant_id AND g.id = a.posting_group_id
            LEFT JOIN {SCHEMA}.posting_groups o
              ON o.tenant_id = g.tenant_id AND o.id = g.reverses_group_id
            JOIN {SCHEMA}.confirmed_settlements s
              ON s.tenant_id = a.tenant_id AND s.id = a.settlement_id
             AND s.passed_from_settlement_id IS NULL
            WHERE a.tenant_id = :tenant_id
              AND (g.group_kind = 'passed_on' OR o.group_kind = 'passed_on')
            GROUP BY a.settlement_id
        )
        SELECT source AS record, coalesce(drawn.since, held.since) AS since,
               coalesce(drawn.amount, 0) - coalesce(held.amount, 0) AS amount
        FROM drawn FULL JOIN held USING (source)
        WHERE coalesce(drawn.amount, 0) <> coalesce(held.amount, 0)
        """,  # noqa: S608 - own schema and literals; values are bound
    ),
    # The task gives this back within minutes. What stays is on a closed payer's
    # account, or the task is failing: somebody is told, nothing is changed.
    MoneyCheck(
        "billing.part_money_waits",
        4,
        "billing",
        "billing.payment.for_others",
        "Money another customer paid lies unused here. If the payer's account is "
        "closed, open it again: the money then goes back by itself.",
        f"""
        WITH RECURSIVE chain AS (
            SELECT p.id AS part, g.id AS step, 1 AS depth
            FROM {SCHEMA}.confirmed_settlements p
            JOIN {SCHEMA}.posting_groups g
              ON g.tenant_id = p.tenant_id AND g.group_kind = 'settlement_accepted'
             AND g.source_ref = 'settlement:' || p.id::text
            WHERE p.tenant_id = :tenant_id
              AND p.passed_from_settlement_id IS NOT NULL
            UNION ALL
            SELECT c.part, r.id, c.depth + 1
            FROM chain c
            JOIN {SCHEMA}.posting_groups r
              ON r.tenant_id = :tenant_id AND r.reverses_group_id = c.step
        ),
        unused AS (
            SELECT p.id AS record, p.occurred_at AS since,
                   p.amount - coalesce((
                       SELECT sum(a.amount_delta) FROM {SCHEMA}.allocation_effects a
                       WHERE a.tenant_id = p.tenant_id AND a.settlement_id = p.id
                   ), 0) AS amount
            FROM {SCHEMA}.confirmed_settlements p
            JOIN (SELECT part FROM chain GROUP BY part
                  HAVING max(depth) % 2 = 1) standing ON standing.part = p.id
            WHERE p.tenant_id = :tenant_id
        )
        SELECT record, since, amount FROM unused WHERE amount > 0
        """,  # noqa: S608 - own schema and literals; values are bound
        informs=True,
    ),
    MoneyCheck(
        "billing.invoice_not_overpaid",
        4,
        "billing",
        "billing.payment.spread",
        "Reverse what goes over the invoice.",
        f"SELECT record, since, amount FROM ({_OPEN}) o WHERE amount < 0",  # noqa: S608 - own schema and literals; values are bound
    ),
    MoneyCheck(
        "billing.paid_less_expected_tax",
        4,
        "billing",
        "billing.tax.record",
        "Paid less the expected tax: press Record tax withheld on the invoice.",
        f"""
        {_TAX_EXPECTED}
        WHERE h.expected > 0 AND o.amount > h.expected
          AND m.unused >= o.amount - h.expected AND m.unused < o.amount
        """,
        informs=True,
    ),
    MoneyCheck(
        "billing.paid_whole_tax_expected",
        4,
        "billing",
        "billing.tax.record",
        "Paid whole; is there a certificate? Record the tax withheld; if there is "
        "none, use unused money and type the whole amount.",
        f"""
        {_TAX_EXPECTED}
        WHERE h.expected > 0 AND o.amount > 0 AND m.unused >= o.amount
        """,
        informs=True,
    ),
    MoneyCheck(
        "billing.account_without_owner",
        4,
        "billing",
        "billing.account.give_customer",
        "The account names nobody: give it a customer, or a name.",
        f"""
        SELECT a.id AS record, a.created_at AS since, 0 AS amount
        FROM {SCHEMA}.billing_accounts a
        WHERE a.tenant_id = :tenant_id AND a.closed_on IS NULL
          AND a.customer_id IS NULL AND a.holder_name IS NULL
        """,  # noqa: S608 - own schema and literals; values are bound
    ),
    MoneyCheck(
        "billing.closed_account_not_clear",
        4,
        "billing",
        "billing.account.reopen",
        "Money or a debt came after closing: reopen the account and settle it.",
        f"""
        SELECT a.id AS record, a.closed_on AS since, m.left_over AS amount
        FROM {SCHEMA}.billing_accounts a
        CROSS JOIN LATERAL (
            SELECT coalesce(sum(abs(e.total)), 0) AS left_over
            FROM (
                SELECT sum(p.amount_delta) AS total
                FROM {SCHEMA}.posting_effects p
                WHERE p.tenant_id = a.tenant_id AND p.billing_account_id = a.id
                  AND p.lane IN ('receivable', 'available_credit', 'prepaid_funding')
                GROUP BY p.lane, p.currency
            ) e
        ) m
        WHERE a.tenant_id = :tenant_id AND a.closed_on IS NOT NULL
          AND m.left_over <> 0
        """,  # noqa: S608 - own schema and literals; values are bound
        informs=True,
    ),
    MoneyCheck(
        "billing.no_prepaid_open",
        7,
        "billing",
        "billing.invoice.post",
        "Take the payment from the account's money, or void the invoice.",
        f"""
        SELECT o.record, o.since, o.amount FROM ({_OPEN}) o
        JOIN {SCHEMA}.rated_obligations r
          ON r.tenant_id = :tenant_id AND r.id = o.obligation_id
        WHERE r.collection_timing = 'advance' AND o.amount > 0
        """,  # noqa: S608 - own schema and literals; values are bound
    ),
    # A given account that hides its earlier invoices: nobody is reminded of
    # these, so staff see them here.
    MoneyCheck(
        "billing.debt_before_a_gift",
        7,
        "billing",
        "billing.invoice.post",
        "Collect it from whoever had the account before; no reminder is sent.",
        f"""
        SELECT o.record, o.since, o.amount FROM ({_OPEN}) o
        JOIN {SCHEMA}.documents i
          ON i.tenant_id = :tenant_id AND i.id = o.record
        JOIN {SCHEMA}.account_gifts a
          ON a.tenant_id = :tenant_id
         AND a.billing_account_id = i.billing_account_id
        WHERE a.taken_back_at IS NULL AND NOT a.sees_earlier
          AND i.created_at < a.given_at AND o.amount > 0
        """,  # noqa: S608 - own schema and literals; values are bound
        informs=True,
    ),
)

register_money_checks(*CHECKS)
register_money_totals(*TOTALS)

__all__ = ["CHECKS"]
