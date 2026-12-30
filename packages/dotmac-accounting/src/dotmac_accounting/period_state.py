"""Whether a month of a period was reopened, told to reporting."""

from __future__ import annotations

from datetime import date, datetime
from typing import Final
from uuid import UUID

from dotmac_kernel.contributions import Partner
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_accounting.models import FiscalPeriod, PeriodEvent, PostedLedgerLine
from dotmac_accounting.reports import _closing_journals

#: Accounting reports that show their period alone; the others carry balances.
_PERIOD_ONLY: Final = ("accounting.profit_and_loss", "accounting.by_dimension")
#: Those that leave closing entries out: a year's closing changes none of them.
_BEFORE_CLOSING: Final = (
    *_PERIOD_ONLY,
    "accounting.trial_balance_before_closing",
    "accounting.budget_against_actual",
)


class _States:
    def reopened_at(
        self, db: Session, tenant_id: UUID, first: date, last: date, dataset: str = ""
    ) -> datetime | None:
        """When the figures of ``first`` to ``last`` last changed: for a report of
        the books the latest posting in it, else the latest reopening of a month
        touching it."""
        if dataset.startswith("accounting."):
            said = select(func.max(PostedLedgerLine.posted_at)).where(
                PostedLedgerLine.tenant_id == tenant_id,
                PostedLedgerLine.posting_date <= last,
            )
            if dataset in _PERIOD_ONLY:
                said = said.where(PostedLedgerLine.posting_date >= first)
            if dataset in _BEFORE_CLOSING:
                said = said.where(
                    PostedLedgerLine.journal_id.not_in(_closing_journals(tenant_id))
                )
            return db.scalar(said)
        return db.scalar(
            select(func.max(PeriodEvent.occurred_at))
            .join(
                FiscalPeriod,
                (FiscalPeriod.tenant_id == PeriodEvent.tenant_id)
                & (FiscalPeriod.id == PeriodEvent.period_id),
            )
            .where(
                PeriodEvent.tenant_id == tenant_id,
                PeriodEvent.event_kind == "reopen",
                FiscalPeriod.start_date <= last,
                FiscalPeriod.end_date >= first,
            )
        )


PERIOD_STATES: Final = Partner("accounting_periods", _States())
