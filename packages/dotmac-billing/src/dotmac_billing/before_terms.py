"""Open invoices from before the company's first terms, for the money check of
the module that uses unused money on invoices (D-1100). Billing asks its own
tables; the check is declared where the unused money is."""

from __future__ import annotations

import re
from typing import Final
from uuid import UUID

from dotmac_kernel.money_checks import MoneyRow
from sqlalchemy import text
from sqlalchemy.orm import Session

from dotmac_billing.models import SCHEMA
from dotmac_billing.open_amount import open_amount

_QUESTION: Final = f"""
    SELECT d.id AS record, d.issued_at AS since,
           {open_amount(row="d")} AS amount
    FROM {SCHEMA}.documents d
    WHERE d.tenant_id = :tenant_id
      AND d.document_kind = 'invoice' AND d.lifecycle = 'issued'
      AND d.issued_at < (
          SELECT min(t.effective_from)
          FROM {SCHEMA}.billing_terms_defaults_versions t
          WHERE t.tenant_id = d.tenant_id)
      AND (SELECT coalesce(sum(e.amount_delta), 0)
           FROM {SCHEMA}.posting_effects e
           WHERE e.tenant_id = d.tenant_id
             AND e.billing_account_id = d.billing_account_id
             AND e.lane = 'available_credit') > 0
      AND {open_amount(row="d")} > 0
"""  # noqa: S608 - billing's own names and expression; no input reaches it

#: Every table the question names, for the check to say what it reads.
INVOICES_BEFORE_TERMS_TABLES: Final = tuple(
    sorted(set(re.findall(rf"\b{SCHEMA}\.[a-z_]+", _QUESTION)))
)


def invoices_before_terms(db: Session, tenant_id: UUID) -> tuple[MoneyRow, ...]:
    """Each such invoice on an account that has unused money, with what is open."""
    rows = db.execute(text(_QUESTION), {"tenant_id": tenant_id})
    return tuple(MoneyRow(str(r.record), r.since, r.amount) for r in rows)


__all__ = ["INVOICES_BEFORE_TERMS_TABLES", "invoices_before_terms"]
