"""The filing periods of each return layout, made as their time comes.

Calendar months, quarters and years, from the layout's "periods from" up to the
running one. A layout that lacks that day, how often, the days to pay or a
taxpayer number gets none.
"""

from __future__ import annotations

import sys
from datetime import UTC, date, datetime, timedelta
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.display import company_day
from dotmac_kernel.jobs import JobSpec
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_tax import service
from dotmac_tax.models import (
    StatutoryReportDefinition,
    TaxFilingObligation,
    TaxJurisdiction,
)

_MONTHS = {"month": 1, "quarter": 3, "year": 12}
#: One run never makes more than this for one layout.
_MOST = 120


def _after(start: date, months: int) -> date:
    count = start.year * 12 + start.month - 1 + months
    return date(count // 12, count % 12 + 1, 1)


def periods(every: str, begin: date, today: date) -> list[tuple[date, date]]:
    months = _MONTHS[every]
    start = date(begin.year, (begin.month - 1) // months * months + 1, 1)
    found: list[tuple[date, date]] = []
    while start <= today and len(found) < _MOST:
        following = _after(start, months)
        found.append((start, following - timedelta(days=1)))
        start = following
    return found


def incomplete(layout: StatutoryReportDefinition) -> bool:
    """Nobody has said all that its periods need."""
    return not (
        layout.periods_from
        and layout.taxpayer_ref
        and layout.filing_every
        and layout.due_after_days is not None
    )


def open_periods(db: Session, tenant_id: UUID, *, today: date) -> int:
    made = 0
    layouts = db.execute(
        select(StatutoryReportDefinition, TaxJurisdiction.code)
        .join(
            TaxJurisdiction,
            TaxJurisdiction.id == StatutoryReportDefinition.jurisdiction_id,
        )
        .where(
            StatutoryReportDefinition.tenant_id == tenant_id,
            StatutoryReportDefinition.status == "active",
            StatutoryReportDefinition.periods_from.is_not(None),
            StatutoryReportDefinition.taxpayer_ref != "",
            StatutoryReportDefinition.filing_every.is_not(None),
            StatutoryReportDefinition.due_after_days.is_not(None),
        )
        .with_for_update(of=StatutoryReportDefinition)
    ).all()
    for layout, place in layouts:
        held = list(
            db.execute(
                select(
                    TaxFilingObligation.period_start, TaxFilingObligation.period_end
                ).where(
                    TaxFilingObligation.tenant_id == tenant_id,
                    TaxFilingObligation.definition_id == layout.id,
                )
            ).all()
        )
        for start, end in periods(layout.filing_every, layout.periods_from, today):
            if any(first <= end and last >= start for first, last in held):
                continue
            service.create_filing_obligation(
                db,
                tenant_id=tenant_id,
                definition_id=layout.id,
                obligation_ref=f"{place}/{layout.code}/{start:%Y-%m}"[:180],
                period_start=start,
                period_end=end,
                due_on=end + timedelta(days=layout.due_after_days),
                taxpayer_ref=layout.taxpayer_ref,
            )
            made += 1
    return made


def open_periods_job(session: Session, scope: Any, run_context: Any) -> Any:
    made = open_periods(
        session,
        scope.tenant_id,
        today=company_day(session, scope.tenant_id, datetime.now(UTC)),
    )
    outcome = getattr(sys.modules[type(run_context).__module__], "JobOutcome")  # noqa: B009
    return outcome(detail=f"made {made}", counters={"made": made})


TAX_JOBS: Final[tuple[JobSpec, ...]] = (
    JobSpec(
        code="tax.open_periods",
        handler="dotmac_tax.periods:open_periods_job",
        plane="tenant",
        interval_seconds=86400,
        description="Make the filing periods whose time has come.",
    ),
    JobSpec(
        code="tax.ask_references",
        handler="dotmac_tax.references:ask_references_job",
        plane="tenant",
        interval_seconds=900,
        description="Ask about waiting payment references; book the paid ones.",
        permissions=("tax.payment.change",),
    ),
)

__all__ = ["TAX_JOBS", "incomplete", "open_periods", "periods"]
