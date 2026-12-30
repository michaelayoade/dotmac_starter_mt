"""What tax says is still open before a month closes."""

from __future__ import annotations

from datetime import date
from typing import Final
from uuid import UUID

from dotmac_kernel.contributions import Partner
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_tax.models import StatutoryReportDefinition, TaxFilingObligation
from dotmac_tax.settings import MONTH_RETURN


class _Returns:
    code = "tax_return"
    label = "Tax returns not filed"
    right = "tax.return.read"
    level = MONTH_RETURN

    def open_in(
        self, db: Session, tenant_id: UUID, first: date, last: date
    ) -> list[tuple[str, str, str]]:
        """Filing periods that end in the month and are not filed."""
        rows = db.execute(
            select(TaxFilingObligation, StatutoryReportDefinition.name)
            .join(
                StatutoryReportDefinition,
                StatutoryReportDefinition.id == TaxFilingObligation.definition_id,
            )
            .where(
                TaxFilingObligation.tenant_id == tenant_id,
                TaxFilingObligation.status == "open",
                TaxFilingObligation.period_end.between(first, last),
            )
            .order_by(TaxFilingObligation.period_end)
        )
        return [
            (
                f"{name} to {period.period_end.isoformat()}",
                "tax.filing_period",
                str(period.id),
            )
            for period, name in rows
        ]


MONTH_ITEMS: Final = Partner("tax_returns", _Returns())
