"""What shows the returns of a period are filed, for a duty calendar."""

from __future__ import annotations

from datetime import date
from typing import Final
from uuid import UUID

from dotmac_kernel.contributions import Partner
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_tax.models import StatutoryReportDefinition, TaxFilingObligation
from dotmac_tax.periods import incomplete


def returns_filed(
    db: Session, tenant_id: UUID, duty_id: UUID, start: date, end: date
) -> str:
    """done, not_done, or cant_tell when no filing period lies in these days.
    A layout still without how often or the days to pay is not done: its
    periods never come, so the calendar has to say so."""
    layouts = db.scalars(
        select(StatutoryReportDefinition).where(
            StatutoryReportDefinition.tenant_id == tenant_id,
            StatutoryReportDefinition.status == "active",
        )
    ).all()
    if any(incomplete(layout) for layout in layouts):
        return "not_done"
    states = db.scalars(
        select(TaxFilingObligation.status).where(
            TaxFilingObligation.tenant_id == tenant_id,
            TaxFilingObligation.period_start >= start,
            TaxFilingObligation.period_end <= end,
        )
    ).all()
    if not states:
        return "cant_tell"
    return "not_done" if "open" in states else "done"


class _Proof:
    label: Final = "Tax returns of the period filed"
    check: Final = staticmethod(returns_filed)


PROOF: Final = Partner("tax_returns_filed", _Proof())

__all__ = ["PROOF", "returns_filed"]
