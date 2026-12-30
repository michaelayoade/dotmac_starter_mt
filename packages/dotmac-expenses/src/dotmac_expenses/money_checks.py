"""The tax expense claims put on a tax account: what was accepted, less what
was taken back or written down."""

from __future__ import annotations

from typing import Final

from dotmac_kernel.money_checks import MoneyTotal, register_money_totals

_SCHEMA: Final = "mod_expenses"

#: The books' day of an acceptance is the company's day (``consequences``).
_CLAIMED: Final = f"""
    SELECT l.tax_account_ref AS account, l.tax_amount AS amount, c.id AS claim,
           c.currency_code AS currency,
           (c.accepted_at AT TIME ZONE :zone)::date AS day
    FROM {_SCHEMA}.claim_liability_lines l
    JOIN {_SCHEMA}.claim_liabilities c
      ON c.tenant_id = l.tenant_id AND c.id = l.liability_id
    JOIN {_SCHEMA}.claim_accounting_receipts r
      ON r.tenant_id = c.tenant_id AND r.document_id = c.id
     AND r.document_kind = 'claim'
    WHERE l.tenant_id = :tenant_id AND l.tax_amount > 0
"""  # noqa: S608 - own schema and literals; values are bound

_LINES: Final = f"""
    SELECT account, amount, currency, day FROM ({_CLAIMED}) x
    UNION ALL
    SELECT x.account, -x.amount, x.currency,
           (w.reversed_at AT TIME ZONE :zone)::date
    FROM ({_CLAIMED}) x
    JOIN {_SCHEMA}.claim_liability_reversals w
      ON w.tenant_id = :tenant_id AND w.liability_id = x.claim
    UNION ALL
    SELECT a.offset_account_ref, a.amount, c.currency_code,
           (a.adjusted_at AT TIME ZONE :zone)::date
    FROM {_SCHEMA}.claim_liability_adjustments a
    JOIN {_SCHEMA}.claim_liabilities c
      ON c.tenant_id = a.tenant_id AND c.id = a.liability_id
    WHERE a.tenant_id = :tenant_id
      AND a.offset_account_ref IN (
        SELECT l.tax_account_ref FROM {_SCHEMA}.claim_liability_lines l
        WHERE l.tenant_id = a.tenant_id AND l.liability_id = a.liability_id
          AND l.tax_amount > 0)
    UNION ALL
    -- tax taken back by a card refund, and back again where undone
    SELECT l.tax_account_ref, -s.sign * coalesce(f.tax_taken, l.tax_amount),
           c.currency_code,
           CASE s.sign WHEN 1 THEN f.refunded_on ELSE f.undone_on END
    FROM {_SCHEMA}.expense_card_refunds f
    CROSS JOIN (VALUES (1), (-1)) s(sign)
    JOIN {_SCHEMA}.claim_liability_lines l
      ON l.tenant_id = f.tenant_id AND l.claim_line_id = f.claim_line_id
    JOIN {_SCHEMA}.claim_liabilities c
      ON c.tenant_id = l.tenant_id AND c.id = l.liability_id
    WHERE f.tenant_id = :tenant_id AND f.booked AND l.tax_amount > 0
      AND (s.sign = 1 OR f.undone_on IS NOT NULL)
"""  # noqa: S608 - own schema and literals; values are bound

#: A card line as its entry was booked: in the card's own currency where there is
#: a rate, so that each currency of the books is compared with itself.
_OF_LINE: Final = "CASE WHEN l.rate IS NULL THEN l.booked_{0} ELSE l.{1} END"
_CURRENCY: Final = _OF_LINE.format("currency", "currency_code")
_AMOUNT: Final = _OF_LINE.format("amount", "amount")

#: What a foreign line's entry rounded away, booked beside it in our money
#: (``cards._book_rounding``), as a debit of the waiting account.
_ROUNDING: Final = (
    "CASE WHEN l.rate IS NULL THEN 0 ELSE "
    "(l.booked_amount - round(l.amount * l.rate, 6)) "
    "* CASE l.direction WHEN 'out' THEN 1 ELSE -1 END END"
)

#: What stands in the card waiting account: each line on its booked day, less
#: what a claim, private spending, a refund or a repayment took from it.
_WAITING: Final = f"""
    SELECT l.waiting_account_id::text AS account, {_CURRENCY} AS currency,
           CASE l.direction WHEN 'out' THEN {_AMOUNT}
                ELSE -({_AMOUNT}) END AS amount, l.booked_day AS day
    FROM {_SCHEMA}.expense_card_lines l
    WHERE l.tenant_id = :tenant_id AND l.booked_day IS NOT NULL
      AND l.status NOT IN ('double', 'removed')
      -- on the books' side by a hand entry, which this total does not count
      AND l.opening_by_party_id IS NULL
    UNION ALL
    SELECT l.waiting_account_id::text, l.booked_currency, {_ROUNDING}, l.booked_day
    FROM {_SCHEMA}.expense_card_lines l
    WHERE l.tenant_id = :tenant_id AND l.booked_day IS NOT NULL
      AND l.rate IS NOT NULL AND l.status NOT IN ('double', 'removed')
      AND l.opening_by_party_id IS NULL
    UNION ALL
    -- and taken back with a line counter-booked as our own payment
    SELECT l.waiting_account_id::text, l.booked_currency, -({_ROUNDING}),
           l.cleared_on
    FROM {_SCHEMA}.expense_card_lines l
    WHERE l.tenant_id = :tenant_id AND l.direction = 'in' AND l.status = 'matched'
      AND l.booked_day IS NOT NULL AND l.rate IS NOT NULL
      AND NOT EXISTS (
        SELECT 1 FROM {_SCHEMA}.expense_advance_uses u
        WHERE u.tenant_id = l.tenant_id AND u.card_line_id = l.id
          AND u.undone_on IS NULL)
      AND NOT EXISTS (
        SELECT 1 FROM {_SCHEMA}.expense_card_refunds f
        WHERE f.tenant_id = l.tenant_id AND f.back_line_id = l.id
          AND f.undone_on IS NULL)
    UNION ALL
    SELECT c.liability_account_ref, c.currency_code, -c.amount,
           (c.accepted_at AT TIME ZONE :zone)::date
    FROM {_SCHEMA}.claim_liabilities c
    WHERE c.tenant_id = :tenant_id AND c.paid_by = 'company_card'
    UNION ALL
    SELECT c.liability_account_ref, c.currency_code, c.amount,
           (w.reversed_at AT TIME ZONE :zone)::date
    FROM {_SCHEMA}.claim_liabilities c
    JOIN {_SCHEMA}.claim_liability_reversals w
      ON w.tenant_id = c.tenant_id AND w.liability_id = c.id
    WHERE c.tenant_id = :tenant_id AND c.paid_by = 'company_card'
    UNION ALL
    SELECT l.waiting_account_id::text, l.booked_currency,
           -coalesce(a.approved_amount, a.amount), a.paid_on
    FROM {_SCHEMA}.expense_cash_advances a
    JOIN {_SCHEMA}.expense_card_lines l
      ON l.tenant_id = a.tenant_id AND l.id = a.card_line_id
    WHERE a.tenant_id = :tenant_id AND a.paid_on IS NOT NULL
      AND l.booked_day IS NOT NULL
    UNION ALL
    SELECT l.waiting_account_id::text, l.booked_currency,
           coalesce(a.approved_amount, a.amount), a.taken_back_on
    FROM {_SCHEMA}.expense_cash_advances a
    JOIN {_SCHEMA}.expense_card_lines l
      ON l.tenant_id = a.tenant_id AND l.id = a.card_line_id
    WHERE a.tenant_id = :tenant_id AND a.taken_back_on IS NOT NULL
      AND l.booked_day IS NOT NULL
    UNION ALL
    -- money back that was matched and counter-booked (our own payment): not a
    -- refund or a repayment, which have rows of their own
    SELECT l.waiting_account_id::text, {_CURRENCY}, {_AMOUNT},
           l.cleared_on
    FROM {_SCHEMA}.expense_card_lines l
    WHERE l.tenant_id = :tenant_id AND l.direction = 'in' AND l.status = 'matched'
      AND l.booked_day IS NOT NULL
      AND NOT EXISTS (
        SELECT 1 FROM {_SCHEMA}.expense_advance_uses u
        WHERE u.tenant_id = l.tenant_id AND u.card_line_id = l.id
          AND u.undone_on IS NULL)
      AND NOT EXISTS (
        SELECT 1 FROM {_SCHEMA}.expense_card_refunds f
        WHERE f.tenant_id = l.tenant_id AND f.back_line_id = l.id
          AND f.undone_on IS NULL)
    UNION ALL
    -- a repayment by card, and its counter-booking where taken back
    SELECT l.waiting_account_id::text, l.booked_currency, u.amount, u.used_on
    FROM {_SCHEMA}.expense_advance_uses u
    JOIN {_SCHEMA}.expense_card_lines l
      ON l.tenant_id = u.tenant_id AND l.id = u.card_line_id
    WHERE u.tenant_id = :tenant_id AND l.booked_day IS NOT NULL
    UNION ALL
    SELECT l.waiting_account_id::text, l.booked_currency, -u.amount, u.undone_on
    FROM {_SCHEMA}.expense_advance_uses u
    JOIN {_SCHEMA}.expense_card_lines l
      ON l.tenant_id = u.tenant_id AND l.id = u.card_line_id
    WHERE u.tenant_id = :tenant_id AND u.undone_on IS NOT NULL
      AND l.booked_day IS NOT NULL
    UNION ALL
    -- a refund's own entry, in our money: the purchase taken off the waiting
    -- account and any difference of rates (nobody claimed it: only that)
    SELECT l.waiting_account_id::text, l.booked_currency,
           s.sign * CASE WHEN l.id = f.back_line_id
                         THEN coalesce(f.back_booked, l.booked_amount)
                         ELSE -coalesce(f.share_booked, l.booked_amount) END,
           CASE s.sign WHEN 1 THEN f.refunded_on ELSE f.undone_on END
    FROM {_SCHEMA}.expense_card_refunds f
    CROSS JOIN (VALUES (1), (-1)) s(sign)
    JOIN {_SCHEMA}.expense_card_lines l
      ON l.tenant_id = f.tenant_id
     AND (l.id = f.back_line_id
          OR (l.id = f.bought_line_id AND f.claim_line_id IS NULL))
    WHERE f.tenant_id = :tenant_id AND f.booked AND l.booked_day IS NOT NULL
      AND (s.sign = 1 OR f.undone_on IS NOT NULL)
"""  # noqa: S608 - own schema and literals; values are bound

TOTALS: Final = (
    MoneyTotal(
        "expenses.card_waiting",
        9,
        "expenses",
        f"""
        SELECT currency, account, sum(amount) AS total
        FROM ({_WAITING}) lines WHERE day <= :day
        GROUP BY currency, account
        """,  # noqa: S608 - own schema and literals; values are bound
        owner="expenses",
        own=True,
    ),
    MoneyTotal(
        "expenses.tax",
        9,
        "expenses",
        f"""
        SELECT currency, account, sum(amount) AS total
        FROM ({_LINES}) lines WHERE day <= :day
        GROUP BY currency, account
        """,  # noqa: S608 - own schema and literals; values are bound
        owner="expenses",
        own=True,
        tax=True,
    ),
)

register_money_totals(*TOTALS)
