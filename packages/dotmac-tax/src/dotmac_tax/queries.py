"""What other modules may ask of tax: named columns, never a table."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import sqlalchemy as sa

from dotmac_tax.models import TaxRule, TaxSubjectClassification

#: What `withheld_from_us_seen` reads.
WITHHELD_TABLES = tuple(
    model.__table__.fullname for model in (TaxSubjectClassification, TaxRule)
)


def withheld_from_us_seen(tenant_id: UUID) -> sa.Select[Any]:
    """Who a published rule says keeps tax back from the company: ``tenant_id,
    subject_kind, subject_ref, effective_from, effective_to`` (the days of the
    classification). One classification can stand there more than once: use it
    in ``exists``, never to count.

    Asks no right: the caller asks it, and gives nothing of it to a page without.
    """
    c, r = TaxSubjectClassification, TaxRule
    return (
        sa.select(
            c.tenant_id,
            c.subject_kind,
            c.subject_ref,
            c.effective_from,
            c.effective_to,
        )
        .join_from(
            c,
            r,
            (r.tenant_id == c.tenant_id) & (r.tax_code_id == c.tax_code_id),
        )
        .where(
            c.tenant_id == tenant_id,
            r.transaction_side == "withheld_from_us",
            r.is_published,
        )
    )


__all__ = ["WITHHELD_TABLES", "withheld_from_us_seen"]
